"""Extract versioned pitch-deck evidence and its slide citations."""

from dataclasses import dataclass
from json import dumps
from pathlib import Path
import re
from uuid import uuid4

from .grouped_evidence import EvidenceIdentity, ExplicitDeckItem, GroupedDeckExtraction, GroupedDeckExtractionDraft, build_evidence_index

from .grouped_normalization import AuditEvent, normalize_grouped_response
from .llm_client import OpenRouterClient, RequestMetrics
from .pdf_processor import process_pdf
from .schemas import DeckFacts, NumericalClaimDiagnostic, StructuredDeckExtraction

_PROMPT_PATH = Path(__file__).resolve().parents[1] / "prompts" / "extraction.txt"
_V3_PROMPT = _PROMPT_PATH.with_name("extraction_v3.txt")
_GROUPED_PROMPT = _PROMPT_PATH.with_name("extraction_grouped_v1.txt")
_DEEPSEEK_FLASH = "deepseek/deepseek-v4.1-flash"
_DEEPSEEK_CONTEXT_LIMIT = 1_048_576
_DEEPSEEK_OUTPUT_LIMIT = 384_000


class ExtractionError(ValueError):
    """The whole deck cannot be sent or its evidence references are invalid."""


@dataclass(frozen=True, slots=True)
class ExtractionResult:
    facts: DeckFacts
    metrics: RequestMetrics
    slide_count: int
    estimated_request_bytes: int


@dataclass(frozen=True, slots=True)
class StructuredExtractionResult:
    extracted: StructuredDeckExtraction
    metrics: RequestMetrics
    slide_count: int
    estimated_request_bytes: int
    claim_diagnostics: tuple[NumericalClaimDiagnostic, ...]


@dataclass(frozen=True, slots=True)
class GroupedExtractionResult:
    extracted: GroupedDeckExtraction
    source_record_id: str
    evidence_index: dict[str, EvidenceIdentity]
    metrics: RequestMetrics
    slide_count: int
    estimated_request_bytes: int
    schema_version: str = "grouped-v1"
    quarantined: tuple[AuditEvent, ...] = ()
    normalizations: tuple[AuditEvent, ...] = ()


def extract_grouped_deck(
    path: str | Path, client: OpenRouterClient, *, source_record_id: str | None = None,
    audit_dir: Path | None = None,
) -> GroupedExtractionResult:
    """Extract grouped evidence in one call with the existing application settings."""
    record_id = uuid4().hex if source_record_id is None else source_record_id.strip()
    if not record_id:
        raise ValueError("A source record identifier cannot be empty.")
    audit = None

    def parse(raw, count):
        nonlocal audit
        if audit_dir is not None:
            with (audit_dir / "raw-model-response.txt").open("x", encoding="utf-8", newline="") as stream:
                stream.write(client._redact(raw))
        audit = normalize_grouped_response(raw, count, allow_legacy=False)
        return audit.extraction

    result, count, size = _extract(
        path, client, GroupedDeckExtractionDraft, _GROUPED_PROMPT, 96, 20 * 1024 * 1024, 32, 16_384, "none",
        parse_response=parse,
    )
    return GroupedExtractionResult(result.content, record_id, build_evidence_index(result.content, record_id),
                                   result.metrics, count, size, quarantined=audit.quarantined,
                                   normalizations=audit.normalized)


def extract_deck(
    path: str | Path,
    client: OpenRouterClient,
    *,
    dpi: int = 144,
    max_request_bytes: int = 20 * 1024 * 1024,
    max_images: int = 32,
    max_output_tokens: int = 4096,
    reasoning_effort: str | None = None,
) -> ExtractionResult:
    """Extract eight facts with one request, including every slide in PDF order."""
    result, count, size = _extract(
        path, client, DeckFacts, _PROMPT_PATH, dpi, max_request_bytes, max_images,
        max_output_tokens, reasoning_effort,
    )
    return ExtractionResult(result.content, result.metrics, count, size)


def extract_application_deck(path: str | Path, client: OpenRouterClient) -> StructuredExtractionResult:
    """Return V3 facts and atomic numerical claims in one existing multimodal call."""
    result, count, size = _extract(
        path, client, StructuredDeckExtraction, _V3_PROMPT, 96, 20 * 1024 * 1024, 32, 16_384, "none"
    )
    return StructuredExtractionResult(
        result.content, result.metrics, count, size, inspect_numerical_claims(result.content, count),
    )


_INDUSTRY = re.compile(
    r"\bindustry\b|\bworldwide\b|\btotal addressable market\b|"
    r"\bemails sent per day\b|\bbusiness emails percentage\b|\bare business emails\b", re.I
)
_FORECAST = re.compile(r"\bforecast\w*\b|\bproject(?:ion|ed)s?\b|\btarget\b|\bto be profitable\b", re.I)
_CASH = re.compile(r"\bremaining cash\b|\bcash (?:left|remaining)\b|\bleft from (?:the )?last\b|"
                   r"\bbalance of (?:the )?(?:prior|last)\b|\bmonthly burn\b", re.I)
_OPERATIONS = re.compile(r"\bsupport agents?\b|\bpayroll\b", re.I)


def inspect_numerical_claims(
    extraction: StructuredDeckExtraction, slide_count: int,
) -> tuple[NumericalClaimDiagnostic, ...]:
    """Keep in-range citation discrepancies and possible scope errors advisory."""
    descriptions = [
        " ".join((claim.metric.replace("_", " "), *claim.evidence_components))
        for claim in extraction.numerical_claims
    ]
    industry_slides = {
        slide for claim, text in zip(extraction.numerical_claims, descriptions)
        if _INDUSTRY.search(text) for slide in claim.slide_numbers
    }
    diagnostics = []
    for index, (claim, text) in enumerate(zip(extraction.numerical_claims, descriptions)):
        out_of_range = sorted({number for number in claim.slide_numbers if not 1 <= number <= slide_count})
        if out_of_range:
            raise ExtractionError(f"numerical_claims[{index}].slide_numbers is outside the deck range: {out_of_range}.")
        parent = tuple(getattr(extraction.facts, claim.field).evidence.slide_numbers)
        outside = tuple(number for number in dict.fromkeys(claim.slide_numbers) if number not in parent)
        flags = []
        if claim.field == "traction" and (
            _INDUSTRY.search(text) or (
                set(claim.slide_numbers) <= industry_slides
                and claim.time_basis == "unspecified"
                and re.search(r"\byear.on.year growth\b", text, re.I)
            )
        ):
            flags.append("possible_industry_statistic_as_company_traction")
        if claim.field == "team" and _OPERATIONS.search(text):
            flags.append("possible_operating_metric_as_team_evidence")
        if claim.field == "round" and _CASH.search(text):
            flags.append("possible_cash_balance_or_burn_as_fundraising")
        if claim.time_basis == "actual" and _FORECAST.search(text):
            flags.append("possible_forecast_as_actual")
        if claim.field == "round" and re.search(r"\bcurrent\b", text, re.I) and re.search(
            r"\b(?:prior|previous|previously|past)\b", text, re.I
        ):
            flags.append("current_and_prior_round_may_be_conflated")
        diagnostics.append(NumericalClaimDiagnostic(
            index, claim.field, tuple(claim.slide_numbers), parent, outside, tuple(flags),
        ))
    return tuple(diagnostics)


def _extract(path, client, schema, prompt_path, dpi, max_request_bytes, max_images,
             max_output_tokens, reasoning_effort, *, parse_response=None):
    if min(max_request_bytes, max_images, max_output_tokens) <= 0:
        raise ValueError("Extraction limits must be positive.")
    prompt = prompt_path.read_text(encoding="utf-8")
    slides = process_pdf(path, dpi=dpi)
    if len(slides) > max_images:
        raise ExtractionError(f"Deck has {len(slides)} slides, above the local {max_images}-image limit.")

    # Count base64 expansion without allocating another copy of the images.
    # Reserve bytes for JSON fields and request metadata around each slide.
    text_bytes = len(dumps(prompt, ensure_ascii=False).encode("utf-8"))
    text_bytes += len(dumps(schema.model_json_schema(), ensure_ascii=False).encode("utf-8"))
    for slide in slides:
        text_bytes += len(dumps(slide.embedded_text, ensure_ascii=False).encode("utf-8"))
    envelope_bytes = text_bytes + 2048 + 256 * len(slides)
    request_bytes = envelope_bytes + sum(4 * ((len(slide.png_bytes) + 2) // 3) for slide in slides)
    if request_bytes > max_request_bytes:
        raise ExtractionError(
            f"Estimated request is {request_bytes:,} bytes, above the local "
            f"{max_request_bytes:,}-byte limit."
        )

    if client.model_id == _DEEPSEEK_FLASH:
        # Budget one token per text byte and per 16x16 image patch as a local
        # screening estimate. Provider image tokenization can differ.
        image_budget = sum(
            ((slide.width_px + 15) // 16) * ((slide.height_px + 15) // 16)
            for slide in slides
        )
        if max_output_tokens > _DEEPSEEK_OUTPUT_LIMIT:
            raise ExtractionError("Requested output exceeds the DeepSeek output limit.")
        if envelope_bytes + image_budget + max_output_tokens > _DEEPSEEK_CONTEXT_LIMIT:
            raise ExtractionError("Estimated token budget exceeds the DeepSeek context window.")

    options = {}
    if parse_response is not None:
        options["parse_response"] = lambda raw: parse_response(raw, len(slides))
    completion = client.complete_structured(
        prompt, schema, slides=slides, max_tokens=max_output_tokens,
        reasoning_effort=reasoning_effort, **options,
    )
    extracted = completion.content
    if isinstance(extracted, GroupedDeckExtraction):
        for name, group in extracted.groups:
            for item in group.items:
                if any(number > len(slides) for number in item.slide_numbers):
                    raise ExtractionError(f"{name}.{item.ref} cites a slide outside the deck range.")
                if isinstance(item, ExplicitDeckItem) and item.numerical_claim and any(
                    number > len(slides) for number in item.numerical_claim.slide_numbers
                ):
                    raise ExtractionError(f"{name}.{item.ref} numerical claim cites a slide outside the deck range.")
        items = [("company_name", extracted.company_name), ("company_description", extracted.company_description)]
    else:
        items = list(extracted.facts if isinstance(extracted, StructuredDeckExtraction) else extracted)
    if isinstance(extracted, StructuredDeckExtraction):
        items.extend((("company_name", extracted.company_name), ("founding_geography", extracted.founding_geography)))
    for field, fact in items:
        evidence = fact.evidence
        if any(number < 1 or number > len(slides) for number in evidence.slide_numbers):
            raise ExtractionError(f"{field} cites a slide outside the deck's 1–{len(slides)} range.")
        if evidence.verification != "pending":
            raise ExtractionError(f"{field} reports verification during extraction.")

    return completion, len(slides), request_bytes
