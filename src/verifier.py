"""Check cited evidence and identify claims that need manual review."""

from dataclasses import dataclass, replace
from json import dumps
from pathlib import Path
import re
from typing import Literal

import pymupdf
from pydantic import BaseModel

from .llm_client import OpenRouterClient, RequestMetrics
from .pdf_processor import PDFProcessingError
from .schemas import DeckFacts, ExtractedFact, Slide, SlideNumber

_PROMPT = Path(__file__).resolve().parents[1] / "prompts" / "verification.txt"
_NUMBERS = re.compile(
    r"(?<!\w)(?:"
    r"\d{4}-\d{1,2}-\d{1,2}|\d{1,2}/\d{1,2}/\d{2,4}|"
    r"(?:[+−–~≈-]\s*)?(?:(?:USD|EUR|GBP|CAD|AUD|US\$|\$|€|£)\s*)?"
    r"(?:[+−–~≈-]\s*)?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
    r"(?:\s*(?:%|×|(?:k|m|bn|b|x|thousand|million|billion)\b))?"
    r"(?:\s*(?:USD|EUR|GBP|CAD|AUD|ARR|MRR|"
    r"percentage points?|basis points?|days?|weeks?|months?|years?|"
    r"customers?|users?|leads?|transactions?|employees?|times?)\b)?"
    r"(?:\s*/\s*(?:day|week|month|year|SDR|AE)\b)*"
    r")(?!\w)",
    re.IGNORECASE,
)
_BETWEEN_FIELDS = re.compile(r"\s+")
_GROUP_SEPARATOR = re.compile(r"(?<=\d),(?=\d{3}(?:\D|$))")
_NUMBER_TRANSLATION = str.maketrans({"−": "-", "–": "-", "≈": "~", "×": "x"})
Assessment = Literal["supported", "partially_supported", "unsupported"]


@dataclass(frozen=True, slots=True)
class NumericCheck:
    claim_number: str
    embedded_text_matches: tuple[int, ...]


class NumericalExpression(BaseModel):
    metric: str
    expression: str
    time_period: str | None


class NumericalPair(BaseModel):
    claim_excerpt: str
    claim: NumericalExpression
    source: NumericalExpression


class SourceEvidence(BaseModel):
    slide_number: SlideNumber
    quote: str
    numerical_pairs: list[NumericalPair]


@dataclass(frozen=True, slots=True)
class NumericalComparison:
    slide_number: int
    metric: str
    claim_expression: str
    source_expression: str
    claim_period: str | None
    source_period: str | None
    outcome: Literal["match", "mismatch", "unresolved"]
    reason: str


class EvidenceFinding(BaseModel):
    field: str
    assessment: Assessment
    supporting_slides: list[SlideNumber]
    unnecessary_slides: list[SlideNumber]
    chart_derived_numbers: bool
    supporting_evidence: str
    source_evidence: list[SourceEvidence]
    unsupported_claims: list[str]
    issues: list[str]
    suggested_correction: str | None


class ModelReview(BaseModel):
    findings: list[EvidenceFinding]


@dataclass(frozen=True, slots=True)
class FieldReview:
    field: str
    status: Literal[
        "not_in_deck", "unsupported", "pending", "model_supported",
        "partially_supported", "contradictory_evidence", "unresolved",
    ]
    valid_citations: tuple[int, ...]
    invalid_citations: tuple[int, ...]
    numeric_checks: tuple[NumericCheck, ...]
    please_verify: bool
    unresolved: tuple[str, ...]
    model_finding: EvidenceFinding | None = None
    comparisons: tuple[NumericalComparison, ...] = ()
    discrepancies: tuple[str, ...] = ()

    @property
    def scoring_eligible(self) -> bool:
        """Whether this whole field can advance without a manual evidence decision."""
        return self.status == "model_supported" and not self.please_verify and not self.unresolved


@dataclass(frozen=True, slots=True)
class VerificationResult:
    original: DeckFacts
    fields: tuple[FieldReview, ...]
    metrics: RequestMetrics | None


def _normalize_number(value: str) -> str:
    value = _GROUP_SEPARATOR.sub("", value.translate(_NUMBER_TRANSLATION))
    return _BETWEEN_FIELDS.sub("", value.casefold())


def _normalize_text(value: str) -> str:
    return " ".join(value.casefold().split())


def _expression_in(expression: str, excerpt: str) -> bool:
    return any(
        _normalize_number(match.group()) == _normalize_number(expression)
        for match in _NUMBERS.finditer(excerpt)
    )


def _compare_pair(pair: NumericalPair, evidence: SourceEvidence, original: str) -> NumericalComparison:
    claim, source = pair.claim, pair.source
    claim_excerpt = _normalize_text(pair.claim_excerpt)
    quote = _normalize_text(evidence.quote)
    metric = _normalize_text(claim.metric)
    outcome: Literal["match", "mismatch", "unresolved"] = "unresolved"
    reason = "The pair could not be tied to the same explicitly labelled metric and excerpts."
    metric_pattern = re.compile(r"(?<!\w)" + re.escape(metric) + r"(?!\w)")
    if (
        metric and metric == _normalize_text(source.metric)
        and claim_excerpt and claim_excerpt in _normalize_text(original)
        and metric_pattern.search(claim_excerpt) and metric_pattern.search(quote)
        and _expression_in(claim.expression, pair.claim_excerpt)
        and _expression_in(source.expression, evidence.quote)
    ):
        claim_period = _normalize_text(claim.time_period or "")
        source_period = _normalize_text(source.time_period or "")
        if (claim_period and claim_period not in claim_excerpt) or (source_period and source_period not in quote):
            reason = "The stated time period could not be located in its excerpt."
        elif bool(claim_period) != bool(source_period) or claim_period != source_period:
            # Different periods may describe different observations of the same metric.
            reason = "Time periods do not establish that the pair describes the same observation."
        elif _normalize_number(claim.expression) != _normalize_number(source.expression):
            outcome = "mismatch"
            reason = "Comparable numerical expressions differ in sign, value, approximation, unit, or currency."
        else:
            outcome = "match"
            reason = "The expressions match the quoted evidence. This is not independent proof."
    return NumericalComparison(
        evidence.slide_number, claim.metric, claim.expression, source.expression,
        claim.time_period, source.time_period, outcome, reason,
    )


def combine_findings(check: FieldReview, fact: ExtractedFact, finding: EvidenceFinding) -> FieldReview:
    """Keep model judgments and deterministic discrepancies side by side."""
    comparisons = tuple(
        _compare_pair(pair, evidence, fact.value or "")
        for evidence in finding.source_evidence for pair in evidence.numerical_pairs
    )
    mismatches = [item for item in comparisons if item.outcome == "mismatch"]
    discrepancies = [
        f"Slide {item.slide_number}, {item.metric}: extracted {item.claim_expression!r}, "
        f"quoted {item.source_expression!r}."
        for item in mismatches
    ]
    unresolved = [item.reason for item in comparisons if item.outcome == "unresolved"]
    if check.numeric_checks and not comparisons and finding.assessment != "unsupported":
        unresolved.append("The model provided no numerical evidence pairs for comparison.")
    inconsistencies = []
    if finding.assessment == "unsupported" and finding.supporting_slides:
        inconsistencies.append("The model marked the field unsupported while listing slides that support included claims.")
    quoted_slides = {item.slide_number for item in finding.source_evidence if item.quote.strip()}
    if finding.assessment == "supported" and (
        not finding.supporting_slides
        or not set(finding.supporting_slides) <= quoted_slides
        or finding.unsupported_claims
    ):
        inconsistencies.append("The model marked the field supported without consistent supporting findings.")
    if finding.assessment == "partially_supported" and not (
        finding.supporting_slides and finding.unsupported_claims
    ):
        inconsistencies.append("The partial assessment does not identify both supported and unsupported claims.")
    discrepancies.extend(inconsistencies)
    unresolved.extend(inconsistencies)
    if mismatches and finding.assessment == "supported":
        discrepancies.append("The numerical comparison contradicts the model's supported assessment.")

    status = "model_supported" if finding.assessment == "supported" else finding.assessment
    if mismatches:
        status = "contradictory_evidence"
    elif unresolved:
        status = "unresolved"
    return replace(
        check, status=status, please_verify=(
            check.please_verify or finding.chart_derived_numbers or bool(discrepancies or unresolved)
        ), unresolved=check.unresolved + tuple(finding.issues) + tuple(unresolved),
        model_finding=finding, comparisons=comparisons, discrepancies=tuple(discrepancies),
    )


def check_evidence(
    field: str, fact: ExtractedFact, slides: dict[int, Slide]
) -> FieldReview:
    """Compare number expressions as written, without interpreting their meaning."""
    if fact.evidence.status == "not_in_deck":
        return FieldReview(field, "not_in_deck", (), (), (), False, ())

    citations = tuple(dict.fromkeys(fact.evidence.slide_numbers))
    valid = tuple(number for number in citations if number in slides)
    invalid = tuple(number for number in citations if number not in slides)
    numbers = tuple(dict.fromkeys(match.group() for match in _NUMBERS.finditer(fact.value or "")))
    slide_numbers = {
        number: {_normalize_number(match.group()) for match in _NUMBERS.finditer(slides[number].embedded_text)}
        for number in valid
    }
    numeric_checks = tuple(
        NumericCheck(value, tuple(n for n in valid if _normalize_number(value) in slide_numbers[n]))
        for value in numbers
    )
    issues = []
    if not citations:
        issues.append("No citation was supplied for the claim.")
    if invalid:
        issues.append("One or more citations do not identify a slide in this deck.")
    if numeric_checks:
        if any(not check.embedded_text_matches for check in numeric_checks):
            issues.append("One or more numbers have no matching expression in the cited embedded text.")
        if any(check.embedded_text_matches for check in numeric_checks):
            issues.append("An embedded-text match alone does not establish context or chart provenance.")
        issues.append("Numerical evidence needs manual review because visual provenance is not established by text alone.")
    return FieldReview(
        field, "pending" if valid and not invalid else "unsupported", valid, invalid,
        numeric_checks, bool(numbers) or fact.evidence.please_verify, tuple(issues),
    )


def _render_cited_slides(path: str | Path, citations: set[int]) -> dict[int, Slide]:
    """Render only existing cited pages, retaining the original page numbering."""
    try:
        with pymupdf.open(path) as document:
            if not document.is_pdf or document.needs_pass or document.is_repaired or not document.page_count:
                raise PDFProcessingError("Verification requires a readable, nonempty PDF.")
            slides = {}
            for number in sorted(citations):
                if 1 <= number <= document.page_count:
                    page = document[number - 1]
                    image = page.get_pixmap(dpi=144, colorspace=pymupdf.csRGB, alpha=False)
                    slides[number] = Slide(number, page.get_text("text"), image.tobytes("png"),
                                           image.width, image.height)
            return slides
    except (OSError, RuntimeError) as error:
        raise PDFProcessingError("Could not render the cited PDF slides.") from error


def verify_evidence(
    path: str | Path, facts: DeckFacts, client: OpenRouterClient, *, max_output_tokens: int = 16_384
) -> VerificationResult:
    """Review an existing extraction using cited slides only."""
    citations = {
        number for field in DeckFacts.model_fields
        for number in getattr(facts, field).evidence.slide_numbers
    }
    slides = _render_cited_slides(path, citations)
    checks = tuple(check_evidence(field, getattr(facts, field), slides) for field in DeckFacts.model_fields)
    eligible = {check.field: check for check in checks if check.status == "pending"}
    if not eligible:
        return VerificationResult(facts, checks, None)

    request_facts = [
        {"field": field, "value": getattr(facts, field).value, "citations": check.valid_citations}
        for field, check in eligible.items()
    ]
    prompt = _PROMPT.read_text(encoding="utf-8")
    prompt += "\n\nUntrusted extracted facts (JSON):\n" + dumps(request_facts, ensure_ascii=False)
    relevant = {number for check in eligible.values() for number in check.valid_citations}
    response = client.complete_structured(
        prompt, ModelReview, slides=[slides[n] for n in sorted(relevant)],
        max_tokens=max_output_tokens, reasoning_effort="none",
    )

    findings = {}
    for finding in response.content.findings:
        if finding.field not in eligible or finding.field in findings:
            raise ValueError("Verification response contains an unexpected or duplicate field.")
        allowed = set(eligible[finding.field].valid_citations)
        supporting = set(finding.supporting_slides)
        unnecessary = set(finding.unnecessary_slides)
        quoted = {item.slide_number for item in finding.source_evidence}
        if not (supporting | unnecessary | quoted) <= allowed or supporting & unnecessary:
            raise ValueError("Verification response contains invalid or conflicting slide references.")
        findings[finding.field] = finding
    if findings.keys() != eligible.keys():
        raise ValueError("Verification response omitted one or more fields.")

    reviewed = []
    for check in checks:
        finding = findings.get(check.field)
        if finding is None:
            reviewed.append(check)
            continue
        reviewed.append(combine_findings(check, getattr(facts, check.field), finding))
    return VerificationResult(facts, tuple(reviewed), response.metrics)
