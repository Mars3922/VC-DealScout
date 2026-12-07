"""Conservative screen for quantities that are only chart-axis labels."""

from dataclasses import dataclass
from decimal import Decimal
from itertools import pairwise
import re

from .grouped_evidence import GroupedNumericalClaim

_BARE = re.compile(r"(?P<currency>[$€£])?\s*(?P<value>[+\-−]?\d[\d,]*(?:\.\d+)?)\s*(?P<unit>%|[kmb])?", re.I)
_TOKEN = re.compile(r"(?<![\w.])" + _BARE.pattern + r"(?![\w]|[.,]\d)", re.I)


@dataclass(frozen=True, slots=True)
class Tick:
    key: tuple
    left: float
    right: float
    y: float


def _key(match):
    value = Decimal(match["value"].replace(",", "").replace("−", "-"))
    return match["currency"], (match["unit"] or "").casefold(), value


def _tick_boxes(page):
    return [
        Tick(_key(match), min(x for x, _ in box["box_px"]) / page["width"],
             max(x for x, _ in box["box_px"]) / page["width"],
             sum(y for _, y in box["box_px"]) / 4 / page["height"])
        for box in page["blocks"] if box["confidence"] >= .90
        and (match := _BARE.fullmatch(box["text"].strip()))
    ]


def _consistent_axis(ticks):
    ordered = sorted(ticks, key=lambda tick: tick.y)
    for idx in range(len(ordered) - 3):
        run = ordered[idx:idx + 4]
        spacings = [b.y - a.y for a, b in pairwise(run)]
        deltas = [b.key[2] - a.key[2] for a, b in pairwise(run)]
        if min(spacings) >= .025 and max(spacings) <= min(spacings) * 1.30 and deltas[0] and len(set(deltas)) == 1:
            yield from run


def _looks_like_axis_only(claim, pages):
    amount = _BARE.fullmatch(claim.source_expression.strip())
    if amount is None:
        return False
    key = _key(amount)
    metric = re.compile(r"(?<!\w)" + re.escape(claim.metric) + r"(?!\w)", re.I)
    axis_match = False
    for page in pages:
        # A separate text line explicitly binding the metric to the same amount
        # is evidence beyond an axis tick. Numeric similarity alone is insufficient.
        if any(box["confidence"] >= .90 and metric.search(box["text"]) and
               any(_key(token) == key for token in _TOKEN.finditer(box["text"]))
               for box in page["blocks"]):
            return False
        ticks = _tick_boxes(page)
        for anchor in ticks:
            if anchor.key != key:
                continue
            for edge in ("left", "right"):
                column = [box for box in ticks if box.key[:2] == key[:2]
                          and abs(getattr(box, edge) - getattr(anchor, edge)) <= .012]
                if anchor in _consistent_axis(column):
                    axis_match = True
    return axis_match


def chart_source_issue(claim: GroupedNumericalClaim, pages, ocr_status):
    if claim.source_kind == "axis_tick":
        return "Axis ticks are chart scales and do not establish measured values."
    if claim.source_kind == "chart_estimate":
        return "Chart estimate withheld from automatic scoring pending human review."
    if _looks_like_axis_only(claim, pages):
        return "The quoted value appears in a chart-axis sequence without a separate linked measurement."
    if claim.source_kind == "chart_data_label" and ocr_status != "corroborated":
        return "The claimed chart data label could not be linked to its metric; human review is required."
    return None
