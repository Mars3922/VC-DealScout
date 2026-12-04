"""Experimental 144 DPI claim-to-OCR matching, independent of the pipeline."""

from dataclasses import dataclass
from itertools import product
from math import prod
import re
import unicodedata

CONFIDENCE = 0.90
_DASHES = str.maketrans({"−": "-", "–": "-", "—": "-", "～": "~"})
_NUMBER = re.compile(
    r"(?<!\w)[~≈+\-]?\s*[$€£]?\s*\d[\d,]*(?:\.\d+)?"
    r"(?:\s*(?:[kmb](?![a-z])|%))?\+?(?!\w)", re.I
)
_BARE = re.compile(r"^[~≈+\-]?[$€£]?\d[\d,.]*(?:[%kmb])?\+?$", re.I)
_YEAR = re.compile(r"(?:19|20)\d{2}")


@dataclass(frozen=True)
class Box:
    index: int
    text: str
    confidence: float
    left: float
    top: float
    right: float
    bottom: float

    @property
    def x(self):
        return (self.left + self.right) / 2

    @property
    def y(self):
        return (self.top + self.bottom) / 2


def _plain(text):
    return unicodedata.normalize("NFC", text).translate(_DASHES).casefold()


def _compact(text):
    return "".join(_plain(text).split())


def _literal(expected, observed):
    expected_plain = _plain(expected).strip()
    if expected_plain.isalpha():
        return re.search(r"(?<!\w)" + re.escape(expected_plain) + r"(?!\w)", _plain(observed)) is not None
    needle, haystack = _compact(expected), _compact(observed)
    if not needle:
        return False
    if _BARE.fullmatch(needle):
        return needle == haystack
    # Preserve the distinction between unsigned, negative, positive and approximate.
    leading = r"(?<![\d.,~≈+\-$€£])" if needle[0].isdigit() else ""
    trailing = r"(?![\d%+])" if needle[-1].isdigit() or needle[-1] == "%" else ""
    return re.search(leading + re.escape(needle) + trailing, haystack) is not None


def _boxes(page):
    width, height = page["width"], page["height"]
    return [
        Box(index, block["text"], block["confidence"],
            min(x for x, _ in block["box_px"]) / width,
            min(y for _, y in block["box_px"]) / height,
            max(x for x, _ in block["box_px"]) / width,
            max(y for _, y in block["box_px"]) / height)
        for index, block in enumerate(page["blocks"])
    ]


def _same_line(a, b):
    return abs(a.y - b.y) <= max(0.012, 0.42 * max(a.bottom - a.top, b.bottom - b.top))


def _spans(boxes):
    yield from ((box.text, (box,)) for box in boxes)
    for a in boxes:
        neighbors = [b for b in boxes if b.left >= a.right - 0.004 and b.left - a.right <= 0.045
                     and _same_line(a, b) and b.index != a.index]
        if neighbors:
            b = min(neighbors, key=lambda item: item.left)
            yield f"{a.text} {b.text}", (a, b)


def _near(a, b):
    if a.index == b.index:
        return True
    horizontal_gap = max(0, max(a.left, b.left) - min(a.right, b.right))
    return (
        (_same_line(a, b) and horizontal_gap <= 0.045)
        or (abs(a.y - b.y) <= 0.145 and (horizontal_gap <= 0.007 and abs(a.x - b.x) <= 0.13))
    )


def _connected(group):
    connected = {group[0]}
    while True:
        expanded = connected | {b for b in group if any(_near(a, b) for a in connected)}
        if expanded == connected:
            return len(connected) == len(group)
        connected = expanded


def _table_groups(parts, matches, boxes):
    """Pair table amounts to a row and the closest year header in their column."""
    years = [i for i, part in enumerate(parts) if _YEAR.fullmatch(part.strip())]
    if len(years) != 1:
        return set()
    year_index = years[0]
    amounts = [i for i, part in enumerate(parts) if i != year_index and _BARE.fullmatch(_compact(part))]
    labels = [i for i, part in enumerate(parts) if not _BARE.fullmatch(_compact(part))]
    if len(amounts) != 1 or not labels:
        return set()
    amount_index = amounts[0]
    header_boxes = [box for box in boxes if _YEAR.fullmatch(box.text.strip())]
    groups = set()
    for spans in product(*matches):
        year, amount = spans[year_index][0], spans[amount_index][0]
        potential_headers = sorted(
            (box for box in header_boxes
             if 0 < amount.y - box.y <= 0.16 and abs(amount.x - box.x) <= 0.045),
            key=lambda box: abs(amount.x - box.x),
        )
        if not potential_headers or potential_headers[0] != year:
            continue
        if len(potential_headers) > 1 and abs(
            abs(amount.x - potential_headers[0].x) - abs(amount.x - potential_headers[1].x)
        ) < 0.012:
            continue
        row = [i for i in labels if any(
            _same_line(box, amount) and 0 <= amount.left - box.right <= 0.23 for box in spans[i]
        )]
        if len(row) != 1:
            continue
        # Additional context must be plain text above the table, such as its title.
        if any(not all(box.y <= year.y and box.y < 0.35 for box in spans[i]) for i in labels if i not in row):
            continue
        groups.add(frozenset(box for span in spans for box in span))
    return groups


def _skeleton(text):
    return _compact(_NUMBER.sub("#", _plain(text))).strip(".,;:")


def _minimal(groups):
    return [group for group in groups if not any(other < group for other in groups)]


def potential_contradiction(metric, expression, parts, cited_pages):
    """Compare one explicit inline metric association, abstaining on competing readings."""
    metric_pattern = re.escape(_plain(metric).strip())
    metric_pattern = metric_pattern.replace(r"\ ", r"\s+")
    unit = r"(?:%|[kmb](?![a-z])|times|[x×]|(?:million|billion|thousand|months?|years?|weeks?|days?))"
    number = rf"[~≈+\-]?\s*[$€£]?\s*\d[\d,]*(?:\.\d+)?(?:\s*{unit})?"
    period = r"(?:\s+(?:in|over|for|during|per)\s+(?:the\s+)?(?:past\s+|last\s+)?(?:\d+\s+(?:months?|years?|weeks?|days?)|(?:19|20)\d{2}))?"
    pattern = re.compile(
        rf"^(?:({number})\s+{metric_pattern}|{metric_pattern}\s*(?:[:=]|was|of)?\s*({number}))({period})$",
        re.I,
    )
    def readings(text):
        for clause in re.split(r"[,;](?=\s)|(?<=\.)\s+", _plain(text)):
            match = pattern.fullmatch(clause.strip().rstrip("."))
            if match:
                yield _compact(match[1] or match[2]), _compact(match[3] or "")

    expected = {reading for part in parts for reading in readings(part)
                if reading[0] == _compact(expression)}
    if len(expected) != 1:
        return None
    observed = {}
    for page in cited_pages:
        for box in _boxes(page):
            for reading in readings(box.text):
                observed.setdefault(reading, []).append((page, box))
    if len(observed) > 1:
        return {"status": "ambiguous", "review_required": True,
                "reason": "More than one OCR reading is associated with this metric.", "evidence": [
                    {"deck": page["deck"], "slide": page["slide"], "text": box.text,
                     "confidence": box.confidence, "box_normalized": [box.left, box.top, box.right, box.bottom]}
                    for locations in observed.values() for page, box in locations
                ]}
    if not observed:
        return None
    (seen_value, seen_period), locations = next(iter(observed.items()))
    expected_value, expected_period = next(iter(expected))
    if bool(seen_period) != bool(expected_period) or any(box.confidence < CONFIDENCE for _, box in locations):
        return None
    if (seen_value, seen_period) == (expected_value, expected_period):
        return None
    # An omitted unit or currency may reflect OCR loss. Require both expressions
    # to carry the same types of explicit qualifiers before declaring a conflict.
    def qualifiers(value):
        return bool(re.search(r"[$€£]", value)), bool(re.search(unit + r"$", value, re.I))
    if qualifiers(seen_value) != qualifiers(expected_value):
        return None
    components = []
    for label, pattern_text in (
        ("sign", r"[+\-]"), ("approximation", r"[~≈]"), ("currency", r"[$€£]"),
        ("value", r"\d[\d,.]*"), ("unit or scale", unit + r"$"),
    ):
        if re.findall(pattern_text, seen_value) != re.findall(pattern_text, expected_value):
            components.append(label)
    if seen_period != expected_period:
        components.append("reporting period")
    if not components:
        return None
    return {
        "status": "potential_contradiction", "review_required": True,
        "reason": "Comparable OCR wording conflicts on " + ", ".join(components) + ".",
        "evidence": [
            {"deck": page["deck"], "slide": page["slide"], "text": box.text,
             "confidence": box.confidence, "box_normalized": [box.left, box.top, box.right, box.bottom]}
            for page, box in locations
        ],
    }


def match_claim(parts, cited_pages):
    """Return a review result and the OCR source boxes. Does not modify the claim."""
    parts = tuple(part for part in parts if part.strip())
    if not parts or not cited_pages:
        return {"status": "insufficient", "review_required": True, "reason": "No claim text or cited page.", "evidence": []}
    if all(_BARE.fullmatch(_compact(part)) for part in parts):
        return {"status": "insufficient", "review_required": True,
                "reason": "A bare number has no metric link.", "evidence": []}

    candidates = []
    alternatives = []
    unlinked = False
    for page in cited_pages:
        boxes = _boxes(page)
        spans = list(_spans(boxes))
        matches = [
            [group for text, group in spans if _literal(part, text)]
            for part in parts
        ]
        for part in parts:
            if not _NUMBER.search(part) or _BARE.fullmatch(_compact(part)):
                continue
            distinctive = _skeleton(part)
            for text, group in spans:
                if distinctive != _skeleton(text) or _literal(part, text):
                    continue
                if len(parts) == 1 or all(
                    ref == part or any(_near(a, b) for item in options for a in item for b in group)
                    for ref, options in zip(parts, matches)
                ):
                    alternatives.append((page, frozenset(group)))
        if not all(matches):
            continue
        if prod(map(len, matches)) > 4096:
            unlinked = True
            continue
        if len(parts) > 1 and any(_YEAR.fullmatch(part.strip()) for part in parts):
            groups = _table_groups(parts, matches, boxes)
        else:
            groups = set()
            for spans_for_claim in product(*matches):
                group = tuple(dict.fromkeys(box for span in spans_for_claim for box in span))
                if _connected(group):
                    groups.add(frozenset(group))
        if not groups:
            unlinked = True
        candidates.extend((page, group) for group in _minimal(groups))

    if len(candidates) > 1 or (candidates and alternatives) or unlinked and not candidates:
        status, reason = "ambiguous", "Multiple possible readings or claim components cannot be reliably linked."
    elif alternatives and not candidates:
        status, reason = "mismatch", "Comparable OCR wording contains a different numerical expression."
    elif not candidates:
        status, reason = "insufficient", "No OCR evidence matched all claim components."
    elif min(box.confidence for box in candidates[0][1]) < CONFIDENCE:
        status, reason = "insufficient", "The candidate includes a low-confidence OCR line."
    else:
        status, reason = "corroborated", "All claim components matched in a linked cited-slide group."
    evidence = [
        {"deck": page["deck"], "slide": page["slide"], "text": box.text,
         "confidence": box.confidence, "box_normalized": [box.left, box.top, box.right, box.bottom]}
        for page, group in candidates + alternatives for box in sorted(group, key=lambda item: item.index)
    ]
    return {"status": status, "review_required": status != "corroborated", "reason": reason, "evidence": evidence}
