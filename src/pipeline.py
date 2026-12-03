"""Coordinate one deck screening run across the processing stages."""

from dataclasses import dataclass, fields, is_dataclass
from datetime import date, datetime, timezone
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
from time import perf_counter
from typing import Literal
from uuid import uuid4

import httpx
from pydantic import BaseModel

from .decision import Decision, calculate_decision, load_rubric
from .extractor import ExtractionResult, extract_deck
from .llm_client import OpenRouterClient, OpenRouterError, RequestMetrics
from .pdf_processor import PDFProcessingError
from .scorer import EvidencePreparation, ScoreResult, prepare_scoring_evidence, score_investment
from .verifier import VerificationResult, verify_evidence

_ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True, slots=True)
class StageSettings:
    prompt_path: Path
    prompt_version: str
    reasoning_effort: str
    max_output_tokens: int


@dataclass(frozen=True, slots=True)
class PipelineConfig:
    extraction: StageSettings = StageSettings(_ROOT / "prompts/extraction_v2.txt", "V2", "none", 16_384)
    verification: StageSettings = StageSettings(_ROOT / "prompts/verification.txt", "structured-evidence", "none", 16_384)
    scoring: StageSettings = StageSettings(_ROOT / "prompts/scoring.txt", "initial", "none", 4096)
    extraction_dpi: int = 96
    max_request_bytes: int = 20 * 1024 * 1024
    max_extraction_images: int = 32
    timeout_seconds: float = 480.0
    model_id: str = "deepseek/deepseek-v4.1-flash"
    env_path: Path = _ROOT / ".env"
    rubric_path: Path = _ROOT / "config/investment_criteria.toml"
    results_dir: Path = _ROOT / "results"


@dataclass(frozen=True, slots=True)
class StageRecord:
    stage: str
    status: str
    duration_seconds: float
    metrics: RequestMetrics | None = None
    request_bytes: int | None = None
    input_slides: tuple[int, ...] = ()
    prompt_version: str | None = None
    prompt_sha256: str | None = None
    api_attempted: bool = False


@dataclass(frozen=True, slots=True)
class PipelineFailure:
    stage: str
    error_type: str
    message: str


@dataclass(frozen=True, slots=True)
class PipelineResult:
    run_dir: Path
    configuration: PipelineConfig
    assessment_completeness: Literal["complete", "evidence_limited", "failed"]
    human_review_required: bool
    reliable_rejection: bool
    extraction: ExtractionResult | None
    verification: VerificationResult | None
    scoring_evidence: EvidencePreparation | None
    scoring: ScoreResult | None
    decision: Decision | None
    failure: PipelineFailure | None
    stages: tuple[StageRecord, ...]
    total_api_cost: float | None
    reported_api_cost_subtotal: float
    elapsed_seconds: float


def _json_value(value):
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if is_dataclass(value):
        return {field.name: getattr(value, field.name) for field in fields(value)}
    if isinstance(value, Path):
        return value.as_posix()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Fraction):
        return {"numerator": value.numerator, "denominator": value.denominator}
    raise TypeError(f"Cannot record {type(value).__name__} in pipeline results.")


def _save(path: Path, data) -> None:
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, default=_json_value, ensure_ascii=False, indent=2)
        stream.write("\n")


class _MeasuredTransport(httpx.BaseTransport):
    def __init__(self, transport: httpx.BaseTransport, max_request_bytes: int):
        self.transport = transport
        self.max_request_bytes = max_request_bytes
        self.request_bytes = None
        self.sent = False

    def handle_request(self, request):
        self.request_bytes = len(request.content)
        if self.request_bytes > self.max_request_bytes:
            raise ValueError("The encoded API request exceeds the configured size limit.")
        self.sent = True
        return self.transport.handle_request(request)

    def close(self) -> None:
        self.transport.close()


class _PipelineClient(OpenRouterClient):
    """Apply per-stage settings without mutating shared module defaults."""

    settings: StageSettings
    stage: str
    on_extraction_slides = None

    def complete_structured(self, prompt, schema, *, slides=(), max_tokens=512, reasoning_effort=None):
        self.input_slides = tuple(slide.slide_number for slide in slides)
        if self.stage == "extraction" and self.on_extraction_slides:
            self.on_extraction_slides(slides)
        original_path = {
            "extraction": _ROOT / "prompts/extraction.txt",
            "verification": _ROOT / "prompts/verification.txt",
            "scoring": _ROOT / "prompts/scoring.txt",
        }[self.stage]
        original = original_path.read_text(encoding="utf-8")
        if not prompt.startswith(original):
            raise ValueError("Could not identify the stage prompt in the module request.")
        template = self.settings.prompt_path.read_text(encoding="utf-8")
        self.prompt_digest = sha256(template.encode("utf-8")).hexdigest()
        result = super().complete_structured(
            template + prompt[len(original):], schema, slides=slides,
            max_tokens=self.settings.max_output_tokens,
            reasoning_effort=self.settings.reasoning_effort,
        )
        self.last_metrics = result.metrics
        return result


def run_screening(
    pdf: str | Path,
    config: PipelineConfig = PipelineConfig(),
    *,
    transport: httpx.BaseTransport | None = None,
) -> PipelineResult:
    """Run the required stages once and write a fresh local record."""
    started = perf_counter()
    run_dir = config.results_dir / ("run-" + uuid4().hex[:12])
    run_dir.mkdir(parents=True, exist_ok=False)
    _save(run_dir / "configuration.json", {
        "source_pdf": Path(pdf), "configuration": config, "verification_dpi": 144,
        "started_at": datetime.now(timezone.utc),
        "retries": 0, "provider_fallback": False,
    })
    stages = []
    extraction = verification = evidence = scoring = decision = failure = None
    stage = "setup"
    stage_started = perf_counter()
    client = None
    transport = transport if transport is not None else httpx.HTTPTransport(retries=0, trust_env=False)
    measured = _MeasuredTransport(transport, config.max_request_bytes)

    def record(stage_name, status, elapsed, *, api=False):
        stages.append(StageRecord(
            stage_name, status, elapsed,
            client.last_metrics if api else None,
            measured.request_bytes if api else None,
            client.input_slides if api else (),
            client.settings.prompt_version if api else None,
            client.prompt_digest if api else None,
            measured.sent if api else False,
        ))

    def begin(stage_name, settings=None):
        nonlocal stage, stage_started
        stage, stage_started = stage_name, perf_counter()
        if settings is not None:
            client.stage, client.settings = stage_name, settings
        client.last_metrics, client.input_slides, client.prompt_digest = None, (), None
        measured.request_bytes, measured.sent = None, False

    def pdf_ready(slides):
        elapsed = perf_counter() - stage_started
        record("pdf_processing", "completed", elapsed)
        _save(run_dir / "pdf.json", {
            "dpi": config.extraction_dpi,
            "slides": [{"slide": item.slide_number, "width": item.width_px, "height": item.height_px,
                        "embedded_text_present": bool(item.embedded_text.strip())} for item in slides],
        })
        begin("extraction", config.extraction)
        client.input_slides = tuple(item.slide_number for item in slides)

    try:
        rubric = load_rubric(config.rubric_path)
        _save(run_dir / "rubric.json", rubric)
        with _PipelineClient(env_path=config.env_path, timeout=config.timeout_seconds,
                             max_retries=0, transport=measured) as client:
            if client.model_id != config.model_id:
                raise ValueError("Configured model does not match the model in .env.")
            begin("extraction", config.extraction)
            client.on_extraction_slides = pdf_ready
            extraction = extract_deck(
                pdf, client, dpi=config.extraction_dpi, max_request_bytes=config.max_request_bytes,
                max_images=config.max_extraction_images, max_output_tokens=config.extraction.max_output_tokens,
                reasoning_effort=config.extraction.reasoning_effort,
            )
            record(stage, "completed", perf_counter() - stage_started, api=True)
            _save(run_dir / "extraction.json", extraction)

            begin("verification", config.verification)
            verification = verify_evidence(pdf, extraction.facts, client,
                                           max_output_tokens=config.verification.max_output_tokens)
            record(stage, "completed" if measured.sent else "no_api_call",
                   perf_counter() - stage_started, api=True)
            _save(run_dir / "verification.json", verification)

            begin("scoring_evidence")
            # Use the same plain JSON representation the scorer accepts for
            # archived reviews, including the nested Pydantic findings.
            review_rows = json.loads(json.dumps(verification.fields, default=_json_value))
            evidence = prepare_scoring_evidence(extraction.facts, review_rows)
            record(stage, "completed", perf_counter() - stage_started)
            _save(run_dir / "scoring-evidence.json", evidence)

            begin("scoring", config.scoring)
            scoring = score_investment(extraction.facts, review_rows, client, rubric=rubric)
            record(stage, "completed", perf_counter() - stage_started, api=True)
            _save(run_dir / "scoring.json", scoring)

            begin("decision")
            decision = calculate_decision(
                {name: item.score for name, item in scoring.scores}, rubric,
                missing_facts=evidence.missing_facts, missing_criteria=scoring.missing_criteria,
                review_flags=scoring.review_flags,
            )
            record(stage, "completed", perf_counter() - stage_started)
    except (OpenRouterError, PDFProcessingError, OSError, ValueError, KeyError, TypeError) as error:
        if isinstance(error, OpenRouterError) and client is not None:
            client.last_metrics = error.metrics
        failed_stage = "pdf_processing" if stage == "extraction" and isinstance(error, PDFProcessingError) else stage
        message = "Pipeline stage could not be completed."
        if isinstance(error, (OpenRouterError, PDFProcessingError)):
            message = str(error)
        elif str(error).startswith(("Verification response", "The encoded API request", "Stage and round",
                                    "Configured model", "Could not identify the stage prompt")):
            message = str(error)
        failure = PipelineFailure(failed_stage, type(error).__name__, message)
        record(failed_stage, "failed", perf_counter() - stage_started,
               api=client is not None and stage in {"extraction", "verification", "scoring"})

    evidence_limited = bool(scoring and (
        scoring.evidence.missing_facts or scoring.missing_criteria or scoring.unresolved_criteria
        or scoring.evidence.excluded
    ))
    completeness = "failed" if failure else "evidence_limited" if evidence_limited else "complete"
    human_review = completeness != "complete" or bool(decision and decision.review_flags)
    calls = [item for item in stages if item.api_attempted]
    costs = [item.metrics.cost if item.metrics else None for item in calls]
    subtotal = sum(cost for cost in costs if cost is not None)
    result = PipelineResult(
        run_dir, config, completeness, human_review,
        bool(not human_review and decision and decision.verdict == "pass"),
        extraction, verification, evidence, scoring, decision if failure is None else None,
        failure, tuple(stages), subtotal if all(cost is not None for cost in costs) else None,
        subtotal, perf_counter() - started,
    )
    _save(run_dir / "result.json", result)
    return result
