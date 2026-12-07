"""Opt-in V5 orchestration with versioned, immutable saved results."""

from contextlib import contextmanager
from dataclasses import dataclass
import json
from pathlib import Path
from time import perf_counter
from uuid import uuid4

import httpx

from .decision import Decision
from .extractor import GroupedExtractionResult, extract_grouped_deck
from .grouped_merge import EvidenceAction, GroupedApplicationForm, GroupedProfile, merge_grouped_profile
from .grouped_scoring import GroupedScoringResult, load_v5_rubric, score_grouped_profile
from .grouped_verification import GroupedVerification, verify_grouped_evidence
from .llm_client import OpenRouterClient, OpenRouterError
from .pipeline import PipelineConfig, StageRecord, _MeasuredTransport, _save

_RUBRIC = Path(__file__).resolve().parents[1] / "config/investment_criteria_v5.toml"


@dataclass(frozen=True, slots=True)
class V5Deck:
    run_dir: Path
    extraction: GroupedExtractionResult
    verification: GroupedVerification
    stages: tuple[StageRecord, ...]
    elapsed_seconds: float


@dataclass(frozen=True, slots=True)
class V5Screening:
    run_dir: Path
    schema_version: str
    profile: GroupedProfile
    verification: GroupedVerification | None
    scoring: GroupedScoringResult | None
    decision: Decision | None
    weights: dict[str, int]
    stages: tuple[StageRecord, ...]
    total_api_cost: float | None
    elapsed_seconds: float
    assessment_completeness: str
    human_review_required: bool
    failure: dict | None = None
    screening_mode: str = "strict"


@contextmanager
def _client(config, transport, run_dir, *, preliminary=False, observe_retry=None):
    measured = _MeasuredTransport(transport if transport is not None else
                                  httpx.HTTPTransport(retries=0, trust_env=False), config.max_request_bytes)
    options = {"pinned_provider": "wafer", "observe_retry": observe_retry} if preliminary else {}
    with OpenRouterClient(env_path=config.env_path, timeout=config.timeout_seconds,
                          max_retries=int(preliminary), transport=measured, diagnostic_dir=run_dir, **options) as client:
        if client.model_id != config.model_id:
            raise ValueError("Configured model does not match the model in .env.")
        yield client, measured


def _retry_observer(run_dir, stage, stages):
    def record(reason, metrics):
        _save(run_dir / f"{stage}-retry-{uuid4().hex[:8]}.json", {"reason": reason, "metrics": metrics})
        stages.append(StageRecord(stage + "_retry", "retrying", metrics.duration_seconds if metrics else 0,
                                  metrics, api_attempted=True))
    return record


def extract_v5_application_deck(
    pdf: str | Path, config: PipelineConfig = PipelineConfig(), *,
    advisory: bool = False, transport=None, progress=None, preliminary: bool = False,
) -> V5Deck:
    started = perf_counter()
    run_dir = config.results_dir / ("v5-deck-" + uuid4().hex[:12])
    run_dir.mkdir(parents=True, exist_ok=False)
    stage = "extraction"
    stages = []
    try:
        if progress:
            progress(15, text="Extracting evidence for five criteria")
        retry = _retry_observer(run_dir, "extraction", stages)
        with _client(config, transport, run_dir, preliminary=preliminary, observe_retry=retry) as (client, measured):
            for attempt in range(1, 3 if preliminary else 2):
                started_attempt = perf_counter()
                audit = run_dir
                if preliminary:
                    audit = run_dir / f"extraction-attempt-{attempt}"
                    audit.mkdir()
                try:
                    extraction = extract_grouped_deck(pdf, client, source_record_id=run_dir.name, audit_dir=audit)
                except OpenRouterError as error:
                    if (preliminary and attempt == 1
                            and any(issue.code == "empty_content" for issue in error.validation_issues)):
                        retry("Extraction returned no model text.", error.metrics)
                        continue
                    raise
                if preliminary and attempt == 1 and not extraction.evidence_index:
                    retry("Extraction returned no usable evidence items.", extraction.metrics)
                    continue
                stages.append(StageRecord("extraction", "completed", perf_counter() - (started_attempt if preliminary else started),
                                          extraction.metrics, measured.request_bytes,
                                          prompt_version="grouped-v1", api_attempted=True))
                break
            _save(run_dir / "extraction.json", extraction)
            stage = "verification"
            if progress:
                progress(65, text="Verifying cited evidence")
            measured.sent, measured.request_bytes = False, None
            verified = verify_grouped_evidence(pdf, extraction, advisory=advisory, client=client)
            stages.append(StageRecord("ocr", verified.ocr.status, verified.ocr.elapsed_seconds))
            if advisory:
                metrics = verified.advisory_metrics
                stages.append(StageRecord("advisory", "failed" if verified.advisory_error else "completed",
                                          metrics.duration_seconds if metrics else 0, metrics,
                                          measured.request_bytes, prompt_version="grouped-v1",
                                          api_attempted=measured.sent))
    except (OpenRouterError, ValueError, OSError) as error:
        _record_failure(run_dir, stage, error)
        raise
    deck = V5Deck(run_dir, extraction, verified, tuple(stages), perf_counter() - started)
    _save(run_dir / "result.json", deck)
    return deck


def _record_failure(directory, stage, error):
    _save(directory / "failure.json", {
        "stage": stage, "exception_type": type(error).__name__,
        "metrics": error.metrics if isinstance(error, OpenRouterError) else None,
    })


def run_v5_screening(
    form: GroupedApplicationForm, deck: V5Deck | None = None,
    config: PipelineConfig = PipelineConfig(), *, actions: tuple[EvidenceAction, ...] = (),
    rubric_path: str | Path = _RUBRIC, transport=None, progress=None, preliminary: bool = False,
) -> V5Screening:
    started = perf_counter()
    profile = merge_grouped_profile(form, deck.extraction if deck else None,
                                   deck.verification if deck else None, actions=actions)
    if not any(slot.form_selected or slot.deck for slot in profile.slots):
        raise ValueError("Enter screening information or extract a deck before scoring.")
    rubric = load_v5_rubric(rubric_path)
    run_dir = config.results_dir / ("v5-screen-" + uuid4().hex[:12])
    run_dir.mkdir(parents=True, exist_ok=False)
    _save(run_dir / "rubric.json", rubric)
    if progress:
        progress(40, text="Scoring eligible evidence")
    stage_started = perf_counter()
    response_metrics = measured = client = scoring = failure = None
    retries = []

    def observe_response(raw, metrics):
        nonlocal response_metrics
        response_metrics = metrics
        _save(run_dir / "scoring-response.json", {"model_response": raw, "metrics": metrics})

    try:
        retry = _retry_observer(run_dir, "scoring", retries)
        with _client(config, transport, run_dir, preliminary=preliminary, observe_retry=retry) as (client, measured):
            scoring = score_grouped_profile(
                profile, client, rubric_path=rubric_path, observe_response=observe_response,
                record_context=lambda context: _save(run_dir / "scoring-context.json", context),
                **({"preliminary": True} if preliminary else {}),
            )
    except (OpenRouterError, ValueError, OSError) as error:
        scoring = getattr(error, "partial_scoring", None)
        message = str(error) if not isinstance(error, OSError) else "Local scoring input or audit I/O failed."
        failure = {
            "stage": "scoring", "exception_type": type(error).__name__,
            "message": client.redact_diagnostic(message) if client else message,
            "fields": getattr(error, "fields", ()),
            "criterion_failures": getattr(error, "criterion_failures", ()),
            "issues": getattr(error, "validation_issues", ()),
            "diagnostic": getattr(error, "diagnostic_path", None),
            "metrics": getattr(error, "metrics", None) or response_metrics,
        }
        _save(run_dir / "failure.json", failure)
        if measured and measured.sent and not (run_dir / "scoring-response.json").exists():
            _save(run_dir / "scoring-response.json", {"model_response": None, "metrics": failure["metrics"]})
    if scoring and scoring.rationale_reviews:
        _save(run_dir / "rationale-review.json", {
            "fields": scoring.rationale_reviews,
            "quarantined_text_source": "scoring-response.json",
        })
    decision = scoring.decision if scoring else None
    stages = (deck.stages if deck else ()) + tuple(retries) + (
        StageRecord("scoring", "failed" if failure else "completed", perf_counter() - stage_started,
                    failure["metrics"] if failure else scoring.metrics,
                    measured.request_bytes if measured else None, prompt_version="grouped-v5",
                    api_attempted=bool(measured and measured.sent)),
    )
    cost = [stage.metrics.cost if stage.metrics else None for stage in stages if stage.api_attempted]
    review = bool(preliminary or failure or (decision and (decision.review_flags or decision.missing_information))
                  or (deck and deck.verification.advisory_error))
    result = V5Screening(run_dir, "screening-v5", profile, deck.verification if deck else None,
                         scoring, decision,
                         {key: item["weight_percent"] for key, item in rubric["criteria"].items()},
                         stages, sum(cost) if all(item is not None for item in cost) else None,
                         perf_counter() - started + (deck.elapsed_seconds if deck else 0),
                         "incomplete" if failure else "provisional" if review else "complete",
                         review, failure, "preliminary" if preliminary else "strict")
    _save(run_dir / "result.json", result)
    if progress:
        progress(100, text="Screening result saved")
    return result


def load_v5_record(content: bytes) -> dict:
    record = json.loads(content)
    if not isinstance(record, dict) or record.get("schema_version") != "screening-v5":
        raise ValueError("Choose a saved V5 screening JSON result.")
    if record.get("assessment_completeness") == "incomplete":
        partial = record.get("scoring")
        if (not isinstance(record.get("failure"), dict) or record.get("decision") is not None
                or (partial is not None and (
                    not isinstance(partial, dict) or partial.get("decision") is not None
                    or not isinstance(partial.get("scores"), dict)
                ))):
            raise ValueError("Invalid incomplete V5 screening record.")
    elif not isinstance(record.get("decision"), dict) or not isinstance(record.get("scoring"), dict):
        raise ValueError("Choose a saved V5 screening JSON result.")
    return record
