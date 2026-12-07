"""Optional local OCR observations for claims made in a deck extraction."""

from dataclasses import dataclass
from decimal import Decimal
from importlib.util import find_spec
from pathlib import Path
import re
from time import perf_counter
from typing import Literal

import pymupdf

from .evidence_matcher import match_claim, potential_contradiction
from .grouped_evidence import GroupedNumericalClaim
from .schemas import NumericalClaim

OCR_DPI = 144
_MODELS = ("PP-OCRv6_det_small.onnx", "PP-OCRv6_rec_small.onnx", "ch_ppocr_mobile_v2.0_cls_mobile.onnx")
_DIGITS = re.compile(r"(?<!\d)\d[\d,]*(?:\.\d+)?")


@dataclass(frozen=True, slots=True)
class OCRFinding:
    claim_index: int
    field: str
    status: Literal["corroborated", "ambiguous", "mismatch", "potential_contradiction", "insufficient", "unavailable"]
    review_required: bool
    reason: str
    evidence: list[dict]


@dataclass(frozen=True, slots=True)
class OCRReport:
    dpi: int
    status: Literal["completed", "unavailable", "not_needed"]
    pages: dict[int, dict]
    findings: tuple[OCRFinding, ...]
    elapsed_seconds: float


class OCRUnavailable(RuntimeError):
    """OCR dependencies, bundled models, or the local engine are unavailable."""


def _read_pages(path: Path, numbers: set[int]) -> dict[int, dict]:
    spec = find_spec("rapidocr")
    if spec is None or not spec.origin:
        raise OCRUnavailable("RapidOCR is not installed in this environment.")
    models = Path(spec.origin).parent / "models"
    if not all((models / name).is_file() for name in _MODELS):
        raise OCRUnavailable("RapidOCR's bundled models are unavailable.")
    import cv2
    import numpy as np
    from rapidocr import RapidOCR

    engine = RapidOCR(params={
        "Global.model_root_dir": str(models),
        "Global.max_side_len": 3000, "Global.text_score": 0.50,
        "Global.log_level": "warning",
        "EngineConfig.onnxruntime.intra_op_num_threads": 4,
        "EngineConfig.onnxruntime.inter_op_num_threads": 1,
    })
    pages = {}
    with pymupdf.open(path) as document:
        for number in sorted(numbers):
            if not 1 <= number <= document.page_count:
                continue
            page = document[number - 1]
            pixmap = page.get_pixmap(dpi=OCR_DPI, colorspace=pymupdf.csRGB, alpha=False)
            rgb = np.frombuffer(pixmap.samples_mv, dtype=np.uint8).reshape(pixmap.height, pixmap.width, 3)
            result = engine(cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))
            blocks = [] if result.boxes is None else [
                {"text": text, "confidence": float(score), "box_px": box.tolist()}
                for box, text, score in zip(result.boxes, result.txts, result.scores, strict=True)
            ]
            pages[number] = {
                "deck": path.name, "slide": number, "width": pixmap.width, "height": pixmap.height,
                "blocks": blocks, "embedded_text_present": bool(page.get_text().strip()),
            }
    return pages


def _fold(text: str) -> str:
    return "".join(text.casefold().translate(str.maketrans({"−": "-", "–": "-", "—": "-"})).split())


def _metadata_issue(claim: NumericalClaim | GroupedNumericalClaim) -> str | None:
    expression = _fold(claim.source_expression)
    first = _DIGITS.search(expression)
    if not first or Decimal(first[0].replace(",", "")) != Decimal(claim.magnitude):
        return "The source expression does not match the structured magnitude."
    prefix = expression[:first.start()]
    explicit_sign = "negative" if "-" in prefix else "positive" if "+" in prefix else "unsigned"
    if explicit_sign != claim.sign:
        return "The source expression does not match the structured sign."
    approximation = next((mark for mark in ("approximately", "about", "~", "≈") if mark in prefix), None)
    if approximation != claim.approximation:
        return "The source expression does not match the structured approximation."
    pieces = [_fold(piece) for piece in claim.evidence_components]
    if not any(
        re.search(r"(?<![\d~≈+\-$€£])" + re.escape(expression) + r"(?![\d%+])", piece)
        for piece in pieces
    ):
        return "The literal number is missing from the evidence components."
    for label, value in (
        ("metric", claim.metric.replace("_", " ")), ("currency", claim.currency), ("scale", claim.scale),
        ("unit", claim.unit), ("period", claim.reporting_period),
    ):
        if value is not None and not any(_fold(value) in piece for piece in pieces):
            return f"The specified {label} is missing from the literal evidence components."
    forecast_words = re.compile(r"forecast|projection|projected|target|estimate|scenari|tobeprofitable")
    has_forecast_context = any(forecast_words.search(piece) for piece in pieces)
    forecast_limitation = isinstance(claim, GroupedNumericalClaim) and any(
        issue.startswith("Forecast context was not established") for issue in claim.limitations
    )
    if claim.time_basis == "forecast" and not has_forecast_context and not forecast_limitation:
        return "Forecast context is absent from the evidence components."
    if claim.time_basis == "actual" and has_forecast_context:
        return "The supplied context may describe a forecast rather than an actual result."
    return None


def verify_numerical_claims(path: str | Path, claims: list[NumericalClaim]) -> OCRReport:
    return _verify_claims(path, [(claim.field, claim) for claim in claims])


def verify_grouped_numerical_claims(
    path: str | Path, claims: dict[str, GroupedNumericalClaim],
) -> OCRReport:
    """Reuse the current OCR engine with evidence IDs in the finding keys."""
    return _verify_claims(path, list(claims.items()))


_REPORTED_PAIR = re.compile(r'\s*Reported\s+["“]([^"”]+)["”]\s+of\s+["“]([^"”]+)["”]\s*\.?\s*',
                            re.IGNORECASE)


def _source_parts(claim: NumericalClaim | GroupedNumericalClaim) -> tuple[str, ...]:
    """Construct a comparison for literal metric/value pairs without changing the source record."""
    parts = tuple(claim.evidence_components)
    if not isinstance(claim, GroupedNumericalClaim):
        return parts
    if claim.reporting_period and _fold(claim.reporting_period) not in _fold(claim.metric):
        return parts
    metric, expression = _fold(claim.metric), _fold(claim.source_expression)
    if len(parts) == 1 and (pair := _REPORTED_PAIR.fullmatch(parts[0])):
        if (_fold(pair[1]), _fold(pair[2])) == (metric, expression):
            return (f"{claim.source_expression} {claim.metric}",)
    return parts


_CADENCE = re.compile(r"(?:daily|weekly|monthly|quarterly|annual|annually|yearly|semiannual)\s+", re.I)


def _qualified_comparison(claim: NumericalClaim | GroupedNumericalClaim, parts: tuple[str, ...]):
    """Use a literal inline cadence and metric as one indivisible OCR association."""
    metric = " ".join(claim.metric.casefold().replace("_", " ").split())
    expression = " ".join(claim.source_expression.casefold().split())
    qualifiers = set()
    for part in parts:
        for clause in re.split(r"[,;](?=\s)|(?<=\.)\s+", part):
            clause = " ".join(clause.casefold().split()).rstrip(".")
            if pair := _REPORTED_PAIR.fullmatch(clause):
                if _fold(pair[2]) != _fold(expression):
                    continue
                names = (pair[1],)
            else:
                names = []
                if clause.startswith(expression + " "):
                    names.append(clause[len(expression):].strip())
                if clause.endswith(" " + expression):
                    name = clause[:-len(expression)].strip().rstrip(":=")
                    names.append(re.sub(r"\s+(?:was|of)$", "", name))
            for name in names:
                if _CADENCE.match(metric) and name == metric:
                    qualifiers.add(name)
                elif (cadence := _CADENCE.match(name)) and name[cadence.end():] == metric:
                    qualifiers.add(name)
    if len(qualifiers) != 1:
        return None
    qualified_metric = qualifiers.pop()
    return qualified_metric, (f"{claim.source_expression} {qualified_metric}",)


def _verify_claims(
    path: str | Path, claims: list[tuple[str, NumericalClaim | GroupedNumericalClaim]],
) -> OCRReport:
    started = perf_counter()
    if not claims:
        return OCRReport(OCR_DPI, "not_needed", {}, (), perf_counter() - started)
    numbers = {number for _, claim in claims for number in claim.slide_numbers}
    try:
        pages = _read_pages(Path(path), numbers)
    except (ImportError, OSError, RuntimeError, ValueError):
        findings = tuple(OCRFinding(
            i, label, "unavailable", True,
            "Local OCR was unavailable. Review the original cited slides.", [],
        ) for i, (label, _) in enumerate(claims))
        return OCRReport(OCR_DPI, "unavailable", {}, findings, perf_counter() - started)

    findings = []
    for index, (label, claim) in enumerate(claims):
        issue = _metadata_issue(claim)
        if issue:
            findings.append(OCRFinding(index, label, "insufficient", True, issue, []))
            continue
        if not set(claim.slide_numbers) <= pages.keys():
            findings.append(OCRFinding(
                index, label, "insufficient", True, "One or more of the claim's own cited slides were unavailable.", [],
            ))
            continue
        cited = [pages[number] for number in dict.fromkeys(claim.slide_numbers)]
        parts = _source_parts(claim)
        match = match_claim(parts, cited)
        qualified = _qualified_comparison(claim, parts)
        if qualified and (comparison := potential_contradiction(
            qualified[0], claim.source_expression, qualified[1], cited,
        )):
            match = comparison
        elif match["status"] in {"insufficient", "mismatch"}:
            conflict = potential_contradiction(claim.metric, claim.source_expression, parts, cited)
            if (not conflict and isinstance(claim, GroupedNumericalClaim)
                    and any(_fold(part) == _fold(claim.metric) for part in parts)
                    and any(_fold(part) == _fold(claim.source_expression) for part in parts)
                    and (not claim.reporting_period or _fold(claim.reporting_period) in _fold(claim.metric))):
                conflict = potential_contradiction(
                    claim.metric, claim.source_expression,
                    [f"{claim.source_expression} {claim.metric}"], cited,
                )
            if conflict:
                match = conflict
        findings.append(OCRFinding(index, label, **match))
    return OCRReport(OCR_DPI, "completed", pages, tuple(findings), perf_counter() - started)
