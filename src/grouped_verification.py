"""Item-level verification and scoring eligibility for grouped deck evidence."""

from dataclasses import dataclass
from json import dumps
from pathlib import Path
from typing import Literal

from pydantic import Field

from .chart_evidence import chart_source_issue
from .extractor import GroupedExtractionResult
from .grouped_evidence import ExplicitDeckItem, GroupedModel, InferredDeckItem
from .llm_client import OpenRouterClient, OpenRouterError, RequestMetrics
from .ocr_evidence import OCRReport, _metadata_issue, verify_grouped_numerical_claims
from .schemas import NonEmptyText, SlideNumber
from .verifier import _render_cited_slides

_PROMPT = Path(__file__).resolve().parents[1] / "prompts/verification_grouped_v1.txt"
Assessment = Literal["supports", "contradicts", "unsupported", "unresolved"]
VerificationMethod = Literal["local_metadata", "ocr", "advisory", "policy", "dependency", "chart_source"]


class SourceQuote(GroupedModel):
    slide_number: SlideNumber
    text: NonEmptyText


class ItemAdvisoryFinding(GroupedModel):
    evidence_id: NonEmptyText
    premise_or_statement_support: Assessment
    inference_reasoning: Assessment | None
    reason: NonEmptyText
    citations: list[SlideNumber]
    source_quotes: list[SourceQuote]


class GroupedAdvisoryReview(GroupedModel):
    findings: list[ItemAdvisoryFinding] = Field(min_length=1)


@dataclass(frozen=True, slots=True)
class ItemFinding:
    method: VerificationMethod
    outcome: str
    reason: str


@dataclass(frozen=True, slots=True)
class ItemReview:
    evidence_id: str
    basis: Literal["explicit", "inferred"]
    eligible: bool
    review_required: bool
    findings: tuple[ItemFinding, ...]
    reasoning_assessment: Literal["not_applicable", "not_assessed"] | Assessment
    blocked_premise_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class GroupedVerification:
    source_record_id: str
    items: dict[str, ItemReview]
    ocr: OCRReport
    advisory: tuple[ItemAdvisoryFinding, ...]
    advisory_metrics: RequestMetrics | None
    advisory_error: str | None


def _advisory(path, items, identities, client):
    packet = []
    slides_by_id = {}
    for item in items:
        identity = identities[item.ref]
        cited = set(item.slide_numbers)
        if identity.numerical_source:
            cited.update(identity.numerical_source.slide_numbers)
        slides_by_id[identity.evidence_id] = cited
        packet.append({"evidence_id": identity.evidence_id, "premise_ids": identity.premise_ids,
                       **item.model_dump(mode="json")})
    slides = _render_cited_slides(path, set().union(*slides_by_id.values()))
    absent = set().union(*slides_by_id.values()) - slides.keys()
    if absent:
        raise ValueError("Grouped advisory review could not render all cited slides.")
    prompt = _PROMPT.read_text(encoding="utf-8-sig") + "\n\nEvidence packet:\n" + dumps(packet, ensure_ascii=False)
    response = client.complete_structured(
        prompt, GroupedAdvisoryReview, slides=[slides[n] for n in sorted(slides)],
        max_tokens=16_384, reasoning_effort="none",
    )
    by_id = {identities[item.ref].evidence_id: item for item in items}
    findings = {}
    for finding in response.content.findings:
        key = finding.evidence_id
        if key in findings or key not in by_id:
            raise ValueError("Grouped advisory response contains an unexpected or duplicate evidence ID.")
        is_inferred = isinstance(by_id[key], InferredDeckItem)
        if (finding.inference_reasoning is not None) != is_inferred:
            raise ValueError("Only inferred items require a separate inference reasoning assessment.")
        allowed = set(slides_by_id[key])
        if is_inferred:
            for premise in identities[by_id[key].ref].premise_ids:
                allowed.update(slides_by_id[premise])
        if not (set(finding.citations) | {quote.slide_number for quote in finding.source_quotes}) <= allowed:
            raise ValueError("Grouped advisory response contains an unrelated citation.")
        if (
            finding.premise_or_statement_support in {"supports", "contradicts"}
            or finding.inference_reasoning in {"supports", "contradicts"}
        ) and not (finding.citations and finding.source_quotes):
            raise ValueError("Grouped advisory judgment requires citations and source quotes.")
        findings[key] = finding
    if findings.keys() != by_id.keys():
        raise ValueError("Grouped advisory response omitted evidence items.")
    return findings, response.metrics


def verify_grouped_evidence(
    path: str | Path, extraction: GroupedExtractionResult, *,
    advisory: bool = False, client: OpenRouterClient | None = None,
    withheld_ids: frozenset[str] = frozenset(),
) -> GroupedVerification:
    """Verify each item independently. Model judgments are optional and advisory."""
    if advisory and client is None:
        raise ValueError("An explicit advisory review requires a client.")
    items = [item for _, group in extraction.extracted.groups for item in group.items]
    identities = extraction.evidence_index
    if not withheld_ids <= {identity.evidence_id for identity in identities.values()}:
        raise ValueError("Withheld evidence ID is not part of this extraction.")
    claims = {identities[item.ref].evidence_id: item.numerical_claim for item in items
              if isinstance(item, ExplicitDeckItem) and item.numerical_claim is not None}
    ocr = verify_grouped_numerical_claims(path, claims)
    ocr_by_id = {finding.field: finding for finding in ocr.findings}
    advice, metrics, advisory_error = {}, None, None
    if advisory and client is not None and items:
        try:
            advice, metrics = _advisory(path, items, identities, client)
        except (OpenRouterError, ValueError, OSError) as error:
            advisory_error = f"Advisory review unavailable ({type(error).__name__})."
            if isinstance(error, OpenRouterError):
                metrics = error.metrics
    reviews = {}
    # Explicit premises are processed first, including premises in other groups.
    for item in sorted(items, key=lambda item: item.basis == "inferred"):
        identity = identities[item.ref]
        key = identity.evidence_id
        eligible = key not in withheld_ids
        findings = []
        if not eligible:
            findings.append(ItemFinding("policy", "withheld", "Evidence was explicitly withheld."))
        numeric = claims.get(key)
        if numeric and (issue := _metadata_issue(numeric)):
            eligible = False
            findings.append(ItemFinding("local_metadata", "withheld", issue))
        observation = ocr_by_id.get(key)
        if observation:
            findings.append(ItemFinding("ocr", observation.status, observation.reason))
            if observation.status in {"potential_contradiction", "mismatch"}:
                eligible = False
        if numeric:
            pages = [ocr.pages[n] for n in numeric.slide_numbers if n in ocr.pages]
            if chart_issue := chart_source_issue(numeric, pages, observation.status if observation else None):
                eligible = False
                findings.append(ItemFinding("chart_source", "withheld", chart_issue))
        finding = advice.get(key)
        if finding:
            outcomes = {finding.premise_or_statement_support, finding.inference_reasoning}
            findings.append(ItemFinding("advisory", finding.premise_or_statement_support, finding.reason))
            if outcomes.intersection({"contradicts", "unsupported"}):
                eligible = False
        blocked = tuple(premise for premise in identity.premise_ids if not reviews[premise].eligible)
        if blocked:
            findings.append(ItemFinding("dependency", "withheld", "One or more premises are ineligible."))
            eligible = False
        reasoning = "not_applicable"
        if isinstance(item, InferredDeckItem):
            reasoning = finding.inference_reasoning if finding else "not_assessed"
        reviews[key] = ItemReview(
            key, item.basis, eligible,
            not eligible or item.basis == "inferred" or bool(numeric and numeric.please_verify)
            or bool(observation and observation.review_required)
            or bool(finding and finding.premise_or_statement_support == "unresolved"),
            tuple(findings), reasoning, blocked,
        )
    return GroupedVerification(extraction.source_record_id, reviews, ocr, tuple(advice.values()), metrics, advisory_error)
