"""Conservatively validate one raw grouped extraction without rewriting deck facts."""

from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
import json
import re

from pydantic import TypeAdapter, ValidationError

from .grouped_evidence import (
    GROUP_SLOTS, DeckItem, DraftExplicitItem, ExplicitDeckItem, GroupedDeckExtraction, GroupedNumericalClaim,
    InferredDeckItem, LiteralNumericalEvidence, MissingGap,
)
from .ocr_evidence import _metadata_issue
from .schemas import ExtractedFact

_ITEM = TypeAdapter(DeckItem)
_DRAFT_ITEM = TypeAdapter(DraftExplicitItem | InferredDeckItem)
_COUNT_UNITS = (
    r"active\s+(?:users?|customers?|clients?|accounts?)|paying\s+(?:customers?|clients?)|"
    r"users?|customers?|clients?|advisors?|accounts?|cards?|subscribers?|members?|merchants?|"
    r"companies|company|transactions?|signups?|sign-ups?|orders?|sessions?|downloads?|followers?|"
    r"posts?|queries|people|employees?|pilots?"
)
_NUMBER = re.compile(
    r"(?<![\w.])(?P<bound>more than\s+|over\s+|at least\s+|less than\s+|under\s+|at most\s+)?"
    r"(?P<approx>approximately\s+|about\s+|[~≈]\s*)?"
    r"(?P<sign>[+\-−–])?\s*(?P<currency>[$€£])?\s*"
    r"(?P<value>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(?P<suffix>%|[kmb](?!\w)|\s+(?:percent|times|thousand|million|billion|days?|weeks?|months?|years?|"
    r"hours?|minutes?|seconds?|" + _COUNT_UNITS + r")\b|[x×](?!\w))?"
    r"(?P<trailing_bound>\+)?(?P<comparison>\s+(?:YoY|MoM|QoQ|CAGR)\b)?"
    r"(?![\w]|[.,]\d)", re.I,
)
_COMPOSITE_JOIN = re.compile(r"\s+(?:with|and|alongside|while|to reach)\s+", re.I)
_SCALE = {"k": 1000, "m": 1000000, "b": 1000000000,
          "thousand": 1000, "million": 1000000, "billion": 1000000000}
_FORECAST = re.compile(r"\b(?:forecast\w*|project(?:ed|ions?)?|targets?|estimate\w*|scenarios?|to be profitable)\b", re.I)
_DEFAULT_GAP = {
    "sector_fit": "sector", "stage_and_round": "current_round", "traction": "other_traction",
    "team": "experience", "market_focus": "target_market",
}
_ABSENT = re.compile(r"^(?:not (?:stated|available|provided)|(?:no\b[^.!?]{0,110}\b(?:stated|disclosed|provided|given)))[.!?]?$", re.I)
_GEOGRAPHY_HINT = re.compile(
    r"\b(?:global|worldwide|international|domestic|regional|national|geograph\w*|countr\w*|"
    r"citi(?:es|zens)|city|territor\w*|across|headquarter\w*|based in|launch in|markets? in|focus(?:ed)? on)\b",
    re.I,
)


@dataclass(frozen=True, slots=True)
class AuditEvent:
    path: str
    reason: str
    ref: str | None = None
    changes: dict | None = None


@dataclass(frozen=True, slots=True)
class NormalizedExtraction:
    extraction: GroupedDeckExtraction
    quarantined: tuple[AuditEvent, ...]
    normalized: tuple[AuditEvent, ...]


def _no_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Grouped response contains duplicate JSON keys.")
        result[key] = value
    return result


def _numeric_key(match):
    value = Decimal(match["value"].replace(",", ""))
    suffix = (match["suffix"] or "").strip().casefold()
    return (value * _SCALE.get(suffix, 1), match["currency"], suffix in {"%", "percent"})


def _number_fingerprints(text):
    # Treat alternate signs/approximation as references to the same quantity.
    # Require a currency, percentage, or explicit scale to avoid incidental dates/counts.
    return {_numeric_key(match) for match in _NUMBER.finditer(text)
            if match["currency"] or match["suffix"]}


def _quote_contains(label, components):
    pattern = re.compile(r"(?<!\w)" + re.escape(label) + r"(?!\w)", re.I)
    return any(pattern.search(part) for part in components)


def _isolate_composite_metric(label, components, literal):
    """Keep a quoted metric fragment and its own literal quantity in a composite."""
    stated = _number_fingerprints(literal)
    if not _number_fingerprints(label) - stated:
        return label, components, False
    for join in _COMPOSITE_JOIN.finditer(label):
        prefix, remainder = label[:join.start()].strip(), label[join.end():]
        if (prefix and not _number_fingerprints(prefix) and _number_fingerprints(remainder) - stated
                and _quote_contains(prefix, components)):
            isolated = [part for part in components if not _number_fingerprints(part) - stated]
            # Both fragments already appear verbatim in the supplied source context.
            if not _quote_contains(prefix, isolated):
                isolated.append(prefix)
            if not _quote_contains(literal, isolated):
                isolated.append(literal)
            return prefix, isolated, True
    return label, components, False


def _legacy_label(label, components, expression):
    """Recover literal labels from the archived representation without inventing words."""
    aliases = [
        re.sub(r"\s+round size$", "", label, flags=re.I),
        re.sub(r"^capital\s+", "", label, flags=re.I),
    ]
    for candidate in (label, *aliases):
        if _quote_contains(candidate, components):
            return candidate
    if label.casefold() == "growth multiple":
        growth = re.match(r"^[A-Za-z][A-Za-z ]{0,35}\bgrew\b", expression, re.I)
        if growth and _quote_contains("grew", components):
            return growth[0]
    raise ValueError("Literal metric label is unsupported by the supplied source context.")


def _attach_quoted_count_context(number, components):
    """Recover an omitted bound or count noun only from a unique literal match."""
    quoted = [candidate for part in components for candidate in _NUMBER.finditer(part)]
    literal = number[0].strip()
    if any(candidate[0].strip() == literal for candidate in quoted):
        return number
    context = {}
    for candidate in quoted:
        if any(candidate[key] != number[key] for key in ("value", "sign", "currency", "approx", "comparison", "trailing_bound")):
            continue
        if number["bound"] and candidate["bound"] != number["bound"]:
            continue
        suffix = (candidate["suffix"] or "").strip()
        if candidate["suffix"] != number["suffix"] and (
            number["suffix"] or not re.fullmatch(_COUNT_UNITS, suffix, re.I)
        ):
            continue
        context[candidate[0].strip()] = candidate
    if len(context) == 1:
        return next(iter(context.values()))
    raise ValueError("The exact numerical expression is missing from the literal evidence components.")


def _normalize_number(raw: LiteralNumericalEvidence):
    """Parse literal notation and retain only context that has source support."""
    original = raw.model_dump()
    legacy = isinstance(raw, GroupedNumericalClaim)
    components = list(raw.evidence_components)
    expression = raw.source_expression
    match = _NUMBER.fullmatch(expression)
    if not match and legacy:
        match = next(_NUMBER.finditer(expression), None)
    if not match:
        raise ValueError("Source expression is not an unambiguous single numerical value.")
    match = _attach_quoted_count_context(match, components)
    literal = match[0].strip()
    sign = "negative" if match["sign"] in {"-", "−", "–"} else "positive" if match["sign"] else "unsigned"
    approx = match["approx"].strip().casefold() if match["approx"] else None
    magnitude = match["value"].replace(",", "")
    suffix = (match["suffix"] or "").strip()
    scale = suffix if suffix.casefold() in _SCALE else None
    unit = (suffix or None) if scale is None else None
    currency = match["currency"]
    if legacy:
        old_scale = (raw.scale or "").casefold().rstrip("s")
        if Decimal(raw.magnitude) * _SCALE.get(old_scale, 1) != _numeric_key(match)[0]:
            raise ValueError("The source expression does not match the archived structured magnitude.")
        if raw.sign != sign and not (raw.sign == "positive" and sign == "unsigned"):
            raise ValueError("The source expression does not match the archived structured sign.")
        if raw.approximation != approx:
            raise ValueError("The source expression does not match the archived approximation.")
        if raw.currency in {"$", "€", "£"} and raw.currency != currency:
            raise ValueError("The source expression does not match the archived currency symbol.")
    label = _legacy_label(raw.metric, components, expression) if legacy else raw.metric
    # Narrow lexical equivalence. The metric itself must be named in the quote.
    if label.casefold() == "mrr growth" and _quote_contains("MRR grew", components):
        label = next(found[0] for part in components if (found := re.search(r"\bMRR grew\b", part, re.I)))
    if not _quote_contains(label, components):
        if not legacy or not _quote_contains(label, [expression]):
            raise ValueError("Literal metric label is unsupported by the supplied source context.")
        # The archived source expression already includes this wording verbatim.
        growth_index = next(index for index, part in enumerate(components) if _quote_contains("grew", [part]))
        components[growth_index] = expression
    label, components, isolated = _isolate_composite_metric(label, components, literal)
    limitations = ["Isolated this metric from a quoted composite; adjacent figures are separate evidence."] if isolated else []
    period = raw.reporting_period
    if period and not _quote_contains(period, components):
        period = None
        limitations.append("Reporting period was not established by the quoted source context.")
    time_basis = raw.time_basis
    forecast_context = any(_FORECAST.search(part) for part in components)
    if time_basis == "forecast" and not forecast_context:
        limitations.append("Forecast context was not established by the quoted source context.")
    elif time_basis == "actual" and forecast_context:
        time_basis = "unspecified"
        limitations.append("Source context conflicts with the claimed actual time basis.")
    if legacy and raw.currency and raw.currency != currency and raw.currency not in {"$", "€", "£"}:
        limitations.append("Currency code was not established by the printed numerical expression.")
    if legacy and raw.unit and not unit and raw.unit != raw.currency:
        limitations.append("Unit was not explicit in the printed numerical expression.")
    fields = dict(metric=label, reporting_period=period, time_basis=time_basis,
                  source_expression=literal, evidence_components=components, slide_numbers=raw.slide_numbers,
                  please_verify=raw.please_verify or bool(limitations) or raw.source_kind.startswith("chart")
                  or raw.source_kind == "axis_tick", source_kind=raw.source_kind, magnitude=magnitude, sign=sign,
                  approximation=approx, currency=currency, scale=scale, unit=unit, limitations=tuple(limitations))
    normalized = GroupedNumericalClaim.model_validate(fields, strict=True)
    changes = {key: {"original": original.get(key), "normalized": value}
               for key, value in normalized.model_dump().items() if original.get(key) != value
               and (key in original or value is not None)}
    return normalized, changes


def _dependency_issue(item, candidates):
    if len(item.premise_refs) != len(set(item.premise_refs)):
        return "Inference repeats a premise."
    premise_slides = set()
    for ref in item.premise_refs:
        premise = candidates.get(ref)
        if not isinstance(premise, ExplicitDeckItem):
            return "Inference references a nonexistent, quarantined, or non-explicit premise."
        linked = set(premise.slide_numbers)
        if premise.numerical_claim:
            linked.update(premise.numerical_claim.slide_numbers)
        if not linked.intersection(item.slide_numbers):
            return "Inference does not cite a slide from every supporting premise."
        premise_slides.update(linked)
    if not set(item.slide_numbers) <= premise_slides:
        return "Inference cites a slide outside its supporting premises."
    return None


def normalize_grouped_response(
    raw: str, slide_count: int, *, allow_legacy: bool = True,
) -> NormalizedExtraction:
    """Keep valid items, quarantine invalid items, then enforce the strict schema."""
    decoded = json.loads(raw, object_pairs_hook=_no_duplicate_keys)
    if not isinstance(decoded, dict) or not isinstance(decoded.get("groups"), dict):
        raise ValueError("Grouped response must provide a groups object.")
    groups = decoded["groups"]
    quarantined, normalized = [], []
    facts = {}
    for key in ("company_name", "company_description"):
        try:
            metadata = ExtractedFact.model_validate(decoded.get(key), strict=True, extra="forbid")
            if metadata.evidence.verification != "pending" or any(
                n > slide_count for n in metadata.evidence.slide_numbers
            ):
                raise ValueError("Invalid metadata citations or verification state.")
        except (ValueError, ValidationError):
            quarantined.append(AuditEvent(key, "Invalid, absent, or out-of-range display metadata."))
            metadata = ExtractedFact.model_validate({"value": None, "evidence": {
                "status": "not_in_deck", "slide_numbers": [], "please_verify": False, "verification": "pending",
            }})
        facts[key] = metadata
    output = {}
    raw_refs = Counter(i.get("ref") for section in groups.values() if isinstance(section, dict)
                       for i in (section.get("items") if isinstance(section.get("items"), list) else [])
                       if isinstance(i, dict) and isinstance(i.get("ref"), str))
    locations = {}
    blocked_numbers = []
    withheld_slots = {group: set() for group in GROUP_SLOTS}
    candidates = {}
    for group, slots in GROUP_SLOTS.items():
        section = groups.get(group)
        items = section.get("items") if isinstance(section, dict) else None
        gaps = section.get("gaps") if isinstance(section, dict) else None
        output[group] = {"items": [], "gaps": []}
        if not isinstance(items, list) or not isinstance(gaps, list):
            quarantined.append(AuditEvent(f"groups.{group}", "Malformed group or item/gap list."))
        for index, candidate in enumerate(items if isinstance(items, list) else []):
            path = f"groups.{group}.items.{index}"
            ref = candidate.get("ref") if isinstance(candidate, dict) else None
            number = candidate.get("numerical_claim") if isinstance(candidate, dict) else None
            try:
                legacy = allow_legacy and isinstance(number, dict) and "magnitude" in number
                item = (_ITEM if legacy else _DRAFT_ITEM).validate_python(candidate, strict=True)
                if raw_refs[item.ref] != 1:
                    raise ValueError("Duplicate evidence reference.")
                if item.slot not in slots:
                    raise ValueError("Unknown slot for this group.")
                if any(n > slide_count for n in item.slide_numbers):
                    raise ValueError("Evidence citation outside deck range.")
                if _ABSENT.fullmatch(item.statement):
                    raise ValueError("Statement describes missing information; evidence withheld.")
                if group == "market_focus" and item.slot in {"target_market", "market_priority"} and re.search(
                    r"\b(?:space|industry|sector|segment)\b", item.statement, re.I
                ) and not _GEOGRAPHY_HINT.search(item.statement):
                    raise ValueError("Product or industry category does not establish a geographic target.")
                if isinstance(item, ExplicitDeckItem) and item.numerical_claim:
                    claim, changes = _normalize_number(item.numerical_claim)
                    if any(n > slide_count for n in claim.slide_numbers):
                        raise ValueError("Numerical citation outside deck range.")
                    if issue := _metadata_issue(claim):
                        raise ValueError(issue)
                    if changes:
                        normalized.append(AuditEvent(path, "Normalized numerical notation.", item.ref, changes))
                    item = ExplicitDeckItem.model_validate({
                        **item.model_dump(exclude={"numerical_claim"}), "numerical_claim": claim,
                    }, strict=True)
                elif isinstance(item, DraftExplicitItem):
                    item = ExplicitDeckItem.model_validate(item.model_dump(), strict=True)
            except ValidationError as error:
                quarantined.append(AuditEvent(path, "Item failed strict shape validation: " +
                                               ", ".join(sorted({e["type"] for e in error.errors()})),
                                               ref if isinstance(ref, str) else None))
            except ValueError as error:
                quarantined.append(AuditEvent(path, str(error), ref if isinstance(ref, str) else None))
            else:
                output[group]["items"].append(item)
                candidates[item.ref] = item
                locations[item.ref] = path
                continue
            if isinstance(candidate, dict):
                slot = candidate.get("slot")
                if isinstance(slot, str) and slot in slots:
                    withheld_slots[group].add(slot)
            if isinstance(number, dict):
                text = number.get("source_expression")
                statement = candidate.get("statement")
                citations = (candidate.get("slide_numbers"), number.get("slide_numbers"))
                linked = {n for values in citations if isinstance(values, list)
                          for n in values if type(n) is int and 1 <= n <= slide_count}
                quantities = _number_fingerprints(text) if isinstance(text, str) else set()
                if not quantities and isinstance(statement, str):
                    quantities = _number_fingerprints(statement)
                metric = number.get("metric")
                literal_values = {_numeric_key(found)[0] for found in _NUMBER.finditer(text)} if isinstance(text, str) else set()
                blocked_numbers.append((group, linked, quantities,
                                        metric.casefold() if isinstance(metric, str) else "", literal_values))
        for index, raw_gap in enumerate(gaps if isinstance(gaps, list) else []):
            try:
                gap = MissingGap.model_validate(raw_gap, strict=True)
                if gap.slot not in slots:
                    raise ValueError("Gap has unknown slot.")
            except (ValueError, ValidationError):
                quarantined.append(AuditEvent(f"groups.{group}.gaps.{index}", "Invalid missing-information gap."))
            else:
                output[group]["gaps"].append(gap)
    for group, section in output.items():
        retained = []
        for item in section["items"]:
            claim = item.numerical_claim if isinstance(item, ExplicitDeckItem) else None
            linked = set(item.slide_numbers) | (set(claim.slide_numbers) if claim else set())
            quantities = _number_fingerprints(item.statement)
            if claim:
                # A separately valid structured claim can support its own number.
                quantities -= _number_fingerprints(claim.source_expression)
            plain_values = {_numeric_key(match)[0] for match in _NUMBER.finditer(item.statement)}
            if claim:
                plain_values -= {_numeric_key(match)[0] for match in _NUMBER.finditer(claim.source_expression)}
            overlaps = any(
                (linked & slides or (not slides and source_group == group)) and (
                    quantities & keys or (metric and metric in item.statement.casefold() and plain_values & values)
                )
                for source_group, slides, keys, metric, values in blocked_numbers
            )
            if overlaps and claim is not None and _number_fingerprints(claim.metric) <= _number_fingerprints(claim.source_expression):
                # The verified scoring view uses the claim's own measurement rather
                # than the source sentence's secondary figures.
                overlaps = False
            if overlaps:
                quarantined.append(AuditEvent(locations[item.ref], "Prose repeats a quarantined quantity on a shared slide.", item.ref))
                candidates.pop(item.ref)
                withheld_slots[group].add(item.slot)
            else:
                retained.append(item)
        section["items"] = retained
    for group, section in output.items():
        retained = []
        for item in section["items"]:
            issue = _dependency_issue(item, candidates) if isinstance(item, InferredDeckItem) else None
            if issue:
                quarantined.append(AuditEvent(locations[item.ref], issue, item.ref))
                withheld_slots[group].add(item.slot)
            else:
                retained.append(item)
        section["items"] = retained
        populated = {item.slot for item in retained}
        distinct = {}
        for gap in section["gaps"]:
            if gap.slot in distinct or gap.slot in populated:
                quarantined.append(AuditEvent(f"groups.{group}.gaps", "Duplicate gap or gap overlaps retained evidence."))
            else:
                distinct[gap.slot] = gap
        for slot in sorted(withheld_slots[group] - populated - distinct.keys()):
            distinct[slot] = MissingGap(basis="missing", slot=slot,
                reason="Evidence for this slot was withheld during extraction validation.")
        if not (retained or distinct):
            distinct[_DEFAULT_GAP[group]] = MissingGap(
                basis="missing", slot=_DEFAULT_GAP[group],
                reason="No valid evidence survived extraction validation for this group.",
            )
        section["gaps"] = list(distinct.values())
    for group in groups.keys() - GROUP_SLOTS.keys():
        quarantined.append(AuditEvent("groups", "Unknown group was excluded."))
    result = GroupedDeckExtraction.model_validate({**facts, "groups": output}, strict=True, extra="forbid")
    return NormalizedExtraction(result, tuple(quarantined), tuple(normalized))
