"""Conservative detection and projection of material numbers in scoring prose."""

from decimal import Decimal
import re

from .grouped_normalization import _COUNT_UNITS, _NUMBER, _SCALE

_CLAUSE = re.compile(
    r"(?<=[.!?;])\s+|[\r\n]+|,\s+(?:and|but)\s+(?=[^.,;]{1,70}\b(?:is|are|was|were|has|have)\b)",
    re.I,
)
_METRICS = tuple(re.compile(pattern, re.I) for pattern in (
    r"\b(?:revenue|ARR|MRR|sales|turnover)\b",
    r"\b(?:growth|grew|increase\w*|decrease\w*|expansion|CAGR|YoY|MoM|QoQ)\b",
    r"\b(?:churn|attrition|retention)\b",
    r"\b(?:GMV|TPV|transactions?|payments?|volume|throughput)\b",
    r"\b(?:fund(?:ing|raised)|financing|raised|raising|crowdfunding|runway|valuation|series (?:[A-Z]|(?:pre[- ]?)?seed))\b",
    r"\b(?:spend|spent|burn|cash|balance|costs?|margin|profits?|efficiency)\b",
    r"\b(?:engagement|usage|inboxes|demos?|conversion|leads?|adoption|utilization)\b",
    r"\b(?:" + _COUNT_UNITS + r"|utilities|deployments?|locations?|markets?|cities|countries|engineers?|founders?)\b",
))
_QUALIFIERS = re.compile(r"\b(?:daily|weekly|monthly|quarterly|annually|annual|yearly|FY\s*\d{2,4}|Q[1-4])\b", re.I)
_COUNTS = re.compile(r"^(?:" + _COUNT_UNITS + r"|utilities|inboxes|demos?|leads?|deployments?|engineers?|founders?|cities|countries)\b", re.I)
_INCIDENTAL = re.compile(
    r"\b(?:slides?|pages?|fig(?:ure)?s?|ref(?:erence)?s?|versions?|phases?|series|rounds?|"
    r"score(?:d)?|criterion|ISO|SOC|type|form|model|section|founded in|year)\s*(?:[:#]\s*)?$", re.I,
)
_DURATION = re.compile(
    r"(?:in |over |for |past |last )?\d+(?:\.\d+)?\s+(?:hours?|days?|weeks?|months?|quarters?|years?)",
    re.I,
)
_ISO_CURRENCY = re.compile(r"\b(?:USD|EUR|GBP|CAD|AUD|JPY|INR|CHF)\b", re.I)
_WORD_VALUES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
                "fifteen sixteen seventeen eighteen nineteen twenty").split()
_WORD_NUMBER = re.compile(
    r"\b(" + "|".join(_WORD_VALUES) + r")\s+(?:(hundred|thousand|million|billion)\b|(?=(?:"
    + _COUNT_UNITS + r"|utilities|inboxes|demos?|leads?|engineers?|founders?|percent)\b))", re.I,
)
_CHURN_CONTEXT = re.compile(r"\b(?:net|gross|MRR|ARR|revenue|users?|customers?|logos?)\b", re.I)


def clauses(text):
    return tuple(fragment.strip() for fragment in _CLAUSE.split(text) if fragment.strip())


def _quantities(text, *, literal=False):
    """Yield comparison keys for material values. Literal metadata already names a measurement."""
    text = re.sub(r"(?<!\w)(?:[0-5]\s*/\s*5|\d{1,3}\s*/\s*100)(?!\w)", " ", text)
    for match in _NUMBER.finditer(text):
        before = text[:match.start()].rstrip()
        after = text[match.end():].lstrip()
        if _INCIDENTAL.search(before[-45:]):
            continue
        suffix = (match["suffix"] or "").strip().casefold()
        currency = match["currency"]
        if not currency:
            tag = _ISO_CURRENCY.fullmatch(before.split()[-1]) if before.split() else None
            currency = tag[0].upper() if tag else None
        value = Decimal(match["value"].replace(",", ""))
        marked = currency or suffix
        if not currency and 1900 <= value <= 2100:
            dated = re.search(r"\b(?:FY|CY|in|since|during)\s*$", before, re.I)
            if dated and (not suffix or _COUNTS.match(suffix)):
                continue
            if not marked and not _COUNTS.match(after):
                continue
        if not literal and not (marked or _COUNTS.match(after) or any(p.search(text) for p in _METRICS)):
            continue
        unit = ("percent" if suffix in {"%", "percent"} else
                "multiple" if suffix in {"x", "×", "times"} else
                suffix.rstrip("s") if suffix and suffix not in _SCALE and not _COUNTS.match(suffix) else "")
        sign = (match["sign"] or "").translate(str.maketrans({"−": "-", "–": "-"}))
        if not sign and (word_sign := re.search(r"\b(negative|minus|positive|plus)$", before, re.I)):
            sign = "-" if word_sign[1].casefold() in {"negative", "minus"} else "+"
        bound = ("at least" if match["trailing_bound"] else (match["bound"] or "").strip().casefold())
        if bound == "over" and unit in {"hour", "day", "week", "month", "quarter", "year"}:
            bound = ""
        yield (value * _SCALE.get(suffix, 1), sign, currency, unit, bound)
    for match in _WORD_NUMBER.finditer(text):
        value = Decimal(_WORD_VALUES.index(match[1].casefold()))
        scale = (match[2] or "").casefold()
        after = text[match.end():].lstrip()
        unit = "percent" if re.match(r"percent\b", after, re.I) else ""
        yield (value * {"hundred": 100, **_SCALE}.get(scale, 1), "", None, unit, "")


def material_quantities(text):
    return set(_quantities(text))


def literal_quantities(text):
    return set(_quantities(text, literal=True))


def duration_quantities(period):
    """A linked reporting period can supply its own literal duration."""
    if period and _DURATION.fullmatch(period.strip()):
        return material_quantities(period)
    return set()


def remove_numeric_clauses(text):
    """Retain only sentences and semicolon-delimited clauses safe to separate."""
    fragments = clauses(text)
    blocked = tuple(fragment for fragment in fragments if material_quantities(fragment))
    if not blocked:
        return text, ()
    retained = []
    after_block = False
    for fragment in fragments:
        if fragment in blocked:
            after_block = True
            continue
        if after_block and re.match(
            r"^(?:and|or|but|while|although|this|that|these|those|it|they|which|resulting|therefore)\b",
            fragment, re.I,
        ):
            continue
        retained.append(fragment)
        after_block = False
    return " ".join(retained).strip(), blocked


def uncovered_rationale_parts(text, numbers):
    """Return material passages that cannot be linked by the strict rationale check."""
    for clause in clauses(text):
        parts = re.split(r",(?=\s)|\s+(?:and|while)\s+", clause, flags=re.I)
        if material_quantities(clause) - {key for part in parts for key in material_quantities(part)}:
            yield clause
            continue
        for part in parts:
            wanted = material_quantities(part)
            if not wanted:
                continue
            accepted = set()
            for number in numbers:
                context = " ".join((number.metric, number.reporting_period or "", *number.evidence_components))
                labels = [pattern for pattern in _METRICS if pattern.search(part)]
                if not labels or not any(pattern.search(number.metric) for pattern in labels):
                    continue
                periods = {m[0].casefold().replace("annually", "annual") for m in _QUALIFIERS.finditer(part)}
                source_periods = {m[0].casefold().replace("annually", "annual") for m in _QUALIFIERS.finditer(context)}
                if not periods <= source_periods:
                    continue
                if re.search(r"\b(?:churn|attrition)\b", part, re.I):
                    subjects = {m[0].casefold().rstrip("s") for m in _CHURN_CONTEXT.finditer(part)}
                    source_subjects = {m[0].casefold().rstrip("s") for m in _CHURN_CONTEXT.finditer(number.metric)}
                    if subjects != source_subjects:
                        continue
                accepted.update(literal_quantities(number.source_expression))
                accepted.update(duration_quantities(number.reporting_period))
            if wanted - accepted:
                yield part.strip()


def uncovered_rationale(text, numbers):
    return any(uncovered_rationale_parts(text, numbers))


_CITATION = re.compile(r"\bev-[a-f0-9]{4,64}\.{0,3}(?!\w)", re.I)
_GRAMMAR_WORDS = frozenset("a an the of from in on at was were is are".split())


def _literal_context(text):
    text = _NUMBER.sub(" ", _CITATION.sub(" ", text))
    return tuple(word for word in re.findall(r"[^\W\d_]+", text.casefold()) if word not in _GRAMMAR_WORDS)


def rationale_review(text, numbers):
    """Distinguish a provable literal restatement from an unsupported scoring basis."""
    uncovered = tuple(uncovered_rationale_parts(text, numbers))
    if not uncovered:
        return None
    for part in uncovered:
        wanted = material_quantities(part)
        context = _literal_context(part)
        if not context or not any(
            wanted <= (literal_quantities(number.source_expression) | duration_quantities(number.reporting_period))
            and context in {
                _literal_context(number.metric),
                _literal_context(f"{number.metric} {number.reporting_period or ''}"),
                *(_literal_context(quote) for quote in number.evidence_components),
            }
            for number in numbers
        ):
            return "unsupported_basis"
    return "wording_only"
