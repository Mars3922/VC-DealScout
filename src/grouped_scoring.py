"""Prepare eligible grouped evidence and score the five V5 investment criteria."""

from dataclasses import asdict, dataclass
from datetime import date
from json import dumps, loads
from pathlib import Path
import re
from typing import Literal

from pydantic import model_validator

from .decision import Decision, calculate_decision, load_rubric
from .grouped_evidence import GROUP_SLOTS, ExplicitDeckItem, GroupedModel, GroupedNumericalClaim, InferredDeckItem
from .grouped_normalization import _number_fingerprints
from .grouped_merge import GroupedProfile, GroupName
from .llm_client import OpenRouterClient, RequestMetrics
from .numerical_coverage import (
    clauses, duration_quantities, literal_quantities, material_quantities, rationale_review, remove_numeric_clauses,
    uncovered_rationale,
)
from .schemas import CriterionScoreValue, NonEmptyText
from .scorer import _current_series_b

_ROOT = Path(__file__).resolve().parents[1]
_RUBRIC = _ROOT / "config/investment_criteria_v5.toml"
_PROMPT = _ROOT / "prompts/scoring_grouped_v5.txt"
_MARKET_SLOTS = {"target_market", "market_priority"}
_US = re.compile(r"(?<!\w)(?:U\.?S\.?(?:A\.?)?|(?i:United States)|(?-i:us)(?=\s+(?i:market|customers|sales)))(?!\w)")
_FUTURE_MARKET = re.compile(r"\b(?:future|later|secondary|second phase|planned expansion|expand|expansion|"
                            r"plan(?:s|ning)? to enter|will enter|next market|additional capital)\b", re.I)
_ACTUAL_OR_PRIMARY = re.compile(
    r"\b(?:primary|main|core|initial|priority|current(?:ly)?|actual|"
    r"paying customers?|(?:customer|product) target|sales|customers? in|operat(?:es|ing|ions?))\b", re.I
)
_GLOBAL_TARGET = re.compile(
    r"(?:^\s*(?:global|worldwide|world-wide)(?:[\s,]+(?:explicitly\s+)?including\b|[.!]?\s*$)|"
    r"\b(?:global|worldwide|world-wide)\s+(?:target\b|markets?\b|customers?\b)|"
    r"\b(?:target(?:ing)?|serv(?:es|ing)|markets?)\b.{0,35}\b(?:globally|worldwide|world-wide|global)\b)", re.I
)
_CONTEXT_ONLY = re.compile(
    r"\b(?:incorporat\w*|headquarter\w*|found(?:ed|ing)(?:\s+in|\s+location)|"
    r"nationality|founders? (?:are|from)|registered\s+in)\b", re.I
)
_GEOGRAPHIC_ACTIVITY = re.compile(
    r"\b(?:clients?|customers?|sales|sell(?:s|ing)?|sold|markets?|target|expand|expansion|"
    r"operat(?:es|ing|ions?)|shipping|launch)\b", re.I
)
_VAGUE_MARKET = re.compile(
    r"^\s*(?:international(?: service| product| availability)?|global capabilities|available anywhere|"
    r"cross-border(?: payments?)?|international payments?|global product)\s*[.!]?\s*$", re.I
)
_NEGATED_US = re.compile(
    r"\b(?:no|without|exclud(?:es|ing))\s+(?:a\s+|the\s+)?(?:U\.?S\.?|United States)\b", re.I
)
_CUMULATIVE = re.compile(r"\b(?:total|cumulative|registered)\s+(?:users?|signups?|accounts?)\b|\b(?:signups?|registrations?)\b", re.I)
_OTHER_TRACTION = re.compile(r"\b(?:active users?|dau|mau|wau|revenue|mrr|arr|gmv|volume|growth|retention|"
                             r"engagement|paying customers?|paid customers?|pilots?|churn)\b", re.I)
_FORECAST_START = re.compile(r"^\s*(?:forecast|projections?|projected|target(?:ing)?|expected|estimated|planned|we expect|we project)\b", re.I)
_MISSING_VALUE = {"unknown", "not stated", "not in deck", "not provided", "n/a"}

Coverage = Literal["supported", "missing", "unresolved"]


@dataclass(frozen=True, slots=True)
class SourceReference:
    kind: Literal["pitch_deck", "application_form"]
    record_id: str
    group: GroupName
    slot: str
    slides: tuple[int, ...]
    numerical_slides: tuple[int, ...]
    human_confirmed: bool


@dataclass(frozen=True, slots=True)
class ScoringItem:
    evidence_id: str
    basis: Literal["explicit", "inferred"]
    statement: str
    source: SourceReference
    number: GroupedNumericalClaim | None = None
    premise_ids: tuple[str, ...] = ()
    inference_rationale: str | None = None
    review_required: bool = False


@dataclass(frozen=True, slots=True)
class CriterionInput:
    coverage: Coverage
    evidence_ids: tuple[str, ...]
    maximum: int
    exact: int | None
    policy_note: str | None
    anchor_evidence_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class GroupedScoringEvidence:
    eligible: dict[str, ScoringItem]
    excluded: dict[str, str]
    criteria: dict[str, CriterionInput]
    missing_slots: tuple[str, ...]
    review_flags: tuple[str, ...]
    numerical_withholding: dict[str, tuple[str, ...]]


class RubricInterpretation(GroupedModel):
    statement: NonEmptyText
    evidence_ids: list[NonEmptyText]


class GroupedScoreProposal(GroupedModel):
    score: CriterionScoreValue
    rationale: NonEmptyText
    evidence_ids: list[NonEmptyText]
    rubric_interpretation: RubricInterpretation | None = None

    @model_validator(mode="after")
    def unique_ids(self):
        if len(self.evidence_ids) != len(set(self.evidence_ids)):
            raise ValueError("A score cannot repeat an evidence ID.")
        return self


class GroupedScoreResponse(GroupedModel):
    sector_fit: GroupedScoreProposal
    stage_and_round: GroupedScoreProposal
    traction: GroupedScoreProposal
    team: GroupedScoreProposal
    market_focus: GroupedScoreProposal


@dataclass(frozen=True, slots=True)
class GroupedCriterionScore:
    score: int
    rationale: str
    coverage: Coverage
    evidence_ids: tuple[str, ...]
    sources: dict[str, SourceReference]
    inferred_ids: tuple[str, ...]
    rubric_interpretation: RubricInterpretation | None = None
    validation_status: Literal["validated", "provisional"] = "validated"


@dataclass(frozen=True, slots=True)
class GroupedScoringResult:
    scores: dict[str, GroupedCriterionScore]
    decision: Decision | None
    evidence: GroupedScoringEvidence
    metrics: RequestMetrics
    guide_version: int
    rationale_reviews: dict[str, str]


def load_v5_rubric(path: str | Path = _RUBRIC) -> dict:
    rubric = load_rubric(path)
    if rubric["guide_version"] != 5 or rubric["criteria"].keys() != GROUP_SLOTS.keys():
        raise ValueError("Expected the five-criterion V5 rubric.")
    limits = (rubric["policy"]["stage_and_round"]["series_b_maximum"],
              rubric["policy"]["traction"]["cumulative_users_only_maximum"],
              *(rubric["policy"]["market_focus"][key] for key in (
                  "global_without_explicit_us_score", "us_actual_or_primary_score", "us_future_or_secondary_score",
              )))
    if any(type(value) is not int or not 0 <= value <= 5 for value in limits):
        raise ValueError("V5 criterion limits must be integer scores from 0 to 5.")
    if "missing_information" in rubric["verdict_overrides"]:
        raise ValueError("V5 missing information is reportable and cannot override a verdict.")
    return rubric


def _cumulative_only(item: ScoringItem) -> bool:
    if item.source.slot == "cumulative_users":
        return True
    text = item.number.metric if item.number else item.statement
    return bool(_CUMULATIVE.search(text) and not _OTHER_TRACTION.search(text))


def _exclusion(group, slot, statement, number):
    if group == "traction" and (slot == "forecast" or (number and number.time_basis == "forecast")
                                or _FORECAST_START.search(statement)):
        return "Forecast excluded from actual traction."
    if group == "stage_and_round" and number and number.time_basis == "forecast":
        return "A forecast is not current financing evidence."
    if group == "traction" and number and number.time_basis == "unspecified":
        return "An unspecified time basis cannot establish actual traction."
    if group == "market_focus":
        if slot not in _MARKET_SLOTS or (
            _CONTEXT_ONLY.search(statement) and not _GEOGRAPHIC_ACTIVITY.search(statement)
        ):
            return "Company location alone does not establish geographic market focus."
        if _VAGUE_MARKET.fullmatch(statement):
            return "Generic international availability does not establish an explicit target market."
    if group == "team" and slot == "advisors":
        return "Advisor count or presence alone does not establish team qualifications."
    return None


_TEAM_NETWORK = re.compile(r"\b(?:access to|hiring pipeline|pool of|can recruit)\b", re.I)


def _team_top_anchor_possible(items):
    relevant = [item for item in items if not _TEAM_NETWORK.search(item.statement)]
    return (
        any(item.source.slot == "experience" for item in relevant)
        and any(item.source.slot == "track_record" for item in relevant)
    )


def _numeric_scoring_view(number):
    """Keep the selected measurement distinct from side figures in source prose."""
    stated = _number_fingerprints(number.source_expression)
    quotes = [part for part in number.evidence_components if _number_fingerprints(part) <= stated
              and material_quantities(part) <= literal_quantities(number.source_expression)]
    period = f", {number.reporting_period}" if number.reporting_period else ""
    description = f"{number.metric}: {number.source_expression} ({number.time_basis}{period})."
    return description, number.model_copy(update={"evidence_components": quotes})


def _market_anchor(items, policy):
    """Resolve clear policy cases. Leave nuanced geographic interpretation to the scorer."""
    global_ids, current_us, future_us = [], [], []
    for item in items:
        text = item.statement
        global_target = bool(_GLOBAL_TARGET.search(text))
        us = bool(_US.search(text)) and not _NEGATED_US.search(text)
        if us:
            # A future US plan does not become current because a separate item says global.
            # Direct current/primary activity and explicit global inclusion can qualify.
            future_phrase = _FUTURE_MARKET.search(text)
            if future_phrase:
                expansion = re.split(r"\b(?:except|but|while)\b", text[future_phrase.start():], maxsplit=1,
                                     flags=re.I)[0]
                if _US.search(expansion) and not _NEGATED_US.search(expansion) and not _ACTUAL_OR_PRIMARY.search(expansion):
                    future_us.append(item.evidence_id)
            inclusion = re.search(r"\binclud\w*\b([^;!?]*)", text, re.I)
            if (global_target and inclusion and _US.search(inclusion[1])
                    and not _FUTURE_MARKET.search(inclusion[1]) and not _NEGATED_US.search(inclusion[1])):
                current_us.append(item.evidence_id)
            for clause in re.split(r"[,;]|\b(?:but|while|and plans? to)\b", text, flags=re.I):
                if not _US.search(clause) or _NEGATED_US.search(clause):
                    continue
                if _FUTURE_MARKET.search(clause):
                    future_us.append(item.evidence_id)
                elif (_ACTUAL_OR_PRIMARY.search(clause)
                      or (global_target and re.search(r"\b(?:includ\w*|with)\b", clause, re.I))
                      or _US.fullmatch(clause.strip().rstrip("."))):
                    current_us.append(item.evidence_id)
        elif global_target:
            global_ids.append(item.evidence_id)
    for ids, key, note in (
        (current_us, "us_actual_or_primary_score", "Actual, primary, or explicitly included US target."),
        (future_us, "us_future_or_secondary_score", "Future expansion or secondary US target."),
        (global_ids if not any(_US.search(item.statement) for item in items) else [],
         "global_without_explicit_us_score", "Explicit global target without specific US mention."),
    ):
        if ids:
            return policy[key], note, tuple(dict.fromkeys(ids))
    return None, None, ()


def prepare_grouped_scoring(profile: GroupedProfile, rubric: dict, *, preliminary: bool = False) -> GroupedScoringEvidence:
    eligible = {}
    excluded = {}
    observed = set()
    gaps = []
    flags = []
    withheld = {}
    disputed = [
        (slot.group, set(item.item.numerical_claim.slide_numbers),
         {number[0] for number in literal_quantities(item.item.numerical_claim.source_expression)})
        for slot in profile.slots for item in slot.deck
        if isinstance(item.item, ExplicitDeckItem) and item.item.numerical_claim
        and any(f.outcome in {"potential_contradiction", "mismatch", "contradicts"} for f in item.review.findings)
    ] if preliminary else []

    def without_disputed(text, group, slides):
        values = {value for other, citations, numbers in disputed
                  if group == other or citations.intersection(slides) for value in numbers}
        rejected = tuple(part for part in clauses(text)
                         if any(number[0] in values for number in material_quantities(part)))
        return (" ".join(part for part in clauses(text) if part not in rejected), rejected) if rejected else (text, ())

    def flag_withholding(key, fragments):
        if fragments:
            withheld[key] = tuple(fragments)
            flags.append(f"{key}: numerical coverage requires review. Unsupported numbers were withheld.")

    if profile.original_extraction and profile.original_extraction.quarantined:
        flags.append(f"Extraction quarantined {len(profile.original_extraction.quarantined)} invalid evidence or metadata records.")
    form_target = next((slot.form.value for slot in profile.slots
                        if slot.group == "market_focus" and slot.slot == "target_market"
                        and slot.form_selected and slot.form and slot.form.value.casefold() not in _MISSING_VALUE), None)
    for slot in profile.slots:
        group, name = slot.group, slot.slot
        if slot.gap and not slot.form_selected:
            gaps.append(f"{group}.{name}: {slot.gap.reason}")
        if slot.form and slot.form_selected:
            key = slot.form.evidence_id
            if slot.form.value.casefold().strip(".") in _MISSING_VALUE:
                gaps.append(f"{group}.{name}: Information was not supplied.")
            else:
                observed.add(group)
                reason = _exclusion(group, name, slot.form.value, None)
                statement, fragments = (without_disputed(slot.form.value, group, ())
                                        if preliminary else remove_numeric_clauses(slot.form.value))
                flag_withholding(key, fragments)
                if reason or not statement:
                    excluded[key] = reason or "Material form numbers lack a linked structured claim with a verification record."
                else:
                    eligible[key] = ScoringItem(key, "explicit", statement,
                        SourceReference("application_form", slot.form.source_record_id, group, name, (), (), False))
        for candidate in slot.deck:
            key = candidate.identity.evidence_id
            observed.add(group)
            item, identity = candidate.item, candidate.identity
            number = item.numerical_claim if isinstance(item, ExplicitDeckItem) else None
            reason = candidate.held_reason if not candidate.eligible else _exclusion(group, name, item.statement, number)
            if candidate.conflict and candidate.action is None:
                flags.append(f"{group}.{name}: unresolved form/deck conflict ({key}).")
            if group == "market_focus" and form_target and name in _MARKET_SLOTS:
                if item.statement.casefold().strip(".") != form_target.casefold().strip("."):
                    reason = reason or "Selected form target market takes precedence over deck market context."
                    flags.append(f"{group}.{name}: deck market context differs from the selected form target.")
            if not candidate.eligible or reason:
                excluded[key] = reason or "Evidence is withheld."
                if preliminary and any(f.outcome in {"potential_contradiction", "mismatch", "contradicts"}
                                       for f in candidate.review.findings):
                    flags.append(f"{group}.{name}: contradictory deck evidence was excluded ({key}).")
                    if number:
                        withheld[key] = (number.source_expression,)
                continue
            source = SourceReference("pitch_deck", identity.source.source_record_id, group, name,
                                     tuple(identity.source.slide_numbers),
                                     tuple(identity.numerical_source.slide_numbers) if identity.numerical_source else (),
                                     candidate.confirmed)
            if preliminary:
                statement, fragments = without_disputed(item.statement, group, source.slides)
                rationale = None
                if isinstance(item, InferredDeckItem):
                    rationale, removed = without_disputed(item.rationale, group, source.slides)
                    fragments += removed
                    flags.append(f"{group}.{name}: inference requires human review ({key}).")
                    if removed:
                        statement = ""
                if number:
                    if without_disputed(f"{number.metric}: {number.source_expression}", group, source.numerical_slides)[1]:
                        number = None
                    else:
                        components = [part for part in number.evidence_components
                                      if not without_disputed(part, group, source.numerical_slides)[1]]
                        period = number.reporting_period
                        if period and without_disputed(period, group, source.numerical_slides)[1]:
                            period = None
                        number = number.model_copy(update={"evidence_components": components, "reporting_period": period})
                flag_withholding(key, fragments)
                if not statement:
                    excluded[key] = "The prose repeated a disputed numerical claim."
                    continue
                corroborated = number is not None and any(
                    f.method == "ocr" and f.outcome == "corroborated" for f in candidate.review.findings)
                if ((not corroborated and (number or material_quantities(statement)))
                        or (corroborated and uncovered_rationale(statement, (number,)))):
                    flags.append(f"{group}.{name}: numerical evidence is unverified ({key}).")
                eligible[key] = ScoringItem(
                    key, item.basis, statement, source, number, tuple(identity.premise_ids), rationale,
                    not candidate.confirmed or not corroborated or candidate.review.review_required,
                )
                continue
            statement, fragments = remove_numeric_clauses(item.statement)
            rationale = item.rationale if isinstance(item, InferredDeckItem) else None
            if rationale and material_quantities(rationale):
                fragments += (rationale,)
            if number:
                checked = any(f.method == "ocr" and f.outcome in {"corroborated", "insufficient", "ambiguous"}
                              for f in candidate.review.findings)
                allowed = literal_quantities(number.source_expression)
                period = number.reporting_period or ""
                if (checked and allowed and material_quantities(number.metric) <= allowed
                        and material_quantities(period) <= duration_quantities(period)):
                    numerical_statement, number = _numeric_scoring_view(number)
                    statement = f"{statement} {numerical_statement}".strip()
                    fragments = tuple(part for part in fragments if uncovered_rationale(part, (number,)))
                else:
                    fragments += (f"{number.metric}: {number.source_expression}",)
                    number = None
            flag_withholding(key, fragments)
            if not statement or (rationale and fragments):
                excluded[key] = "Material numerical evidence lacks safe verified claim coverage."
                continue
            eligible[key] = ScoringItem(key, item.basis, statement, source, number, tuple(identity.premise_ids),
                                        rationale, bool(fragments) or candidate.review.review_required
                                        or not candidate.confirmed)
    while True:
        blocked = [key for key, item in eligible.items()
                   if any(premise not in eligible or premise in withheld for premise in item.premise_ids)]
        if not blocked:
            break
        for key in blocked:
            excluded[key] = "A supporting premise is withheld or partially redacted from the scoring projection."
            del eligible[key]
    criteria = {}
    for group in GROUP_SLOTS:
        items = [item for item in eligible.values() if item.source.group == group]
        coverage = "supported" if items else "unresolved" if group in observed else "missing"
        maximum, exact, note = rubric["scoring"]["maximum"], None, None
        anchor_ids = ()
        if not items:
            exact = rubric["scoring"]["missing_score"]
        elif group == "stage_and_round" and any(
            item.source.slot == "current_round" and _current_series_b(item.statement) for item in items
        ):
            maximum = rubric["policy"][group]["series_b_maximum"]
            note = "Current Series B maximum."
        elif group == "traction" and all(_cumulative_only(item) for item in items):
            maximum = rubric["policy"][group]["cumulative_users_only_maximum"]
            note = "Cumulative-user-only maximum."
        elif group == "team" and not _team_top_anchor_possible(items):
            maximum = rubric["scoring"]["maximum"] - 1
            note = "The top Team anchor requires relevant experience and a cited track record."
        elif group == "market_focus":
            exact, note, anchor_ids = _market_anchor(items, rubric["policy"][group])
        criteria[group] = CriterionInput(coverage, tuple(item.evidence_id for item in items), maximum, exact, note,
                                         anchor_ids)
    return GroupedScoringEvidence(eligible, excluded, criteria, tuple(gaps), tuple(dict.fromkeys(flags)), withheld)


class GroupedScoreValidationError(ValueError):
    def __init__(self, message, group, fields):
        super().__init__(message)
        self.fields = tuple(f"{group}.{field}" for field in fields)


def score_grouped_profile(
    profile: GroupedProfile, client: OpenRouterClient, *, rubric_path: str | Path = _RUBRIC,
    observe_response=None, record_context=None, preliminary: bool = False,
) -> GroupedScoringResult:
    """Make one text scoring call and apply the versioned verdict rule locally."""
    rubric = load_v5_rubric(rubric_path)
    evidence = prepare_grouped_scoring(profile, rubric, preliminary=preliminary)
    if preliminary and not evidence.eligible:
        raise ValueError("No usable evidence remains for preliminary scoring.")
    packet = {"rubric": rubric, "evidence": {key: asdict(item) for key, item in evidence.eligible.items()},
              "criterion_inputs": {key: asdict(value) for key, value in evidence.criteria.items()},
              "missing_slots": [gap.split(":", 1)[0] for gap in evidence.missing_slots]}
    prompt = _PROMPT.read_text(encoding="utf-8-sig") + "\n\nScoring packet:\n" + dumps(
        packet, ensure_ascii=False, default=lambda value: value.isoformat() if isinstance(value, date) else value.model_dump(mode="json")
    )
    if record_context:
        record_context({"output_token_limit": 4096, "criterion_inputs": packet["criterion_inputs"],
                        "numerical_withholding_ids": tuple(evidence.numerical_withholding)})
    options = {"observe_response": observe_response} if observe_response else {}
    flags = list(evidence.review_flags)

    def parse_preliminary(raw):
        data = loads(raw)
        if not isinstance(data, dict):
            raise ValueError("Scoring response must be a JSON object.")
        for group in GROUP_SLOTS:
            proposal = data.get(group)
            if not isinstance(proposal, dict):
                continue
            refs = proposal.get("evidence_ids")
            cleaned = list(dict.fromkeys(x for x in refs if isinstance(x, str) and x.strip())) if isinstance(refs, list) else []
            if refs != cleaned:
                flags.append(f"{group}: malformed or repeated evidence references were ignored.")
            proposal["evidence_ids"] = cleaned
            reason = proposal.get("rationale")
            if not isinstance(reason, str) or not reason.strip():
                flags.append(f"{group}: no usable model explanation was returned.")
                proposal["rationale"] = "No usable model explanation was returned."
            # V6 keeps optional commentary in the audited raw response.
            if proposal.pop("rubric_interpretation", None) is not None:
                flags.append(f"{group}: optional model commentary retained in the audit for review.")
        return GroupedScoreResponse.model_validate(data, strict=True, extra="forbid")

    if preliminary:
        options["parse_response"] = parse_preliminary
    response = client.complete_structured(prompt, GroupedScoreResponse, max_tokens=4096,
                                          reasoning_effort="none", **options)
    result = {}
    failures = []
    review_notes = {}
    for group, proposed in response.content:
        try:
            if preliminary:
                result[group] = _preliminary_criterion(group, proposed, evidence, rubric, flags, review_notes)
            else:
                result[group] = _validate_criterion(group, proposed, evidence, rubric, flags, review_notes)
        except GroupedScoreValidationError as error:
            failures.append(error)
    if failures:
        primary = failures[0]
        primary.fields = tuple(field for error in failures for field in error.fields)
        primary.criterion_failures = tuple({"fields": error.fields, "message": str(error)} for error in failures)
        primary.partial_scoring = GroupedScoringResult(
            result, None, evidence, response.metrics, rubric["guide_version"], review_notes,
        )
        raise primary
    missing = tuple(group for group, item in result.items() if item.coverage == "missing")
    decision = calculate_decision({group: item.score for group, item in result.items()}, rubric,
                                  missing_facts=evidence.missing_slots, missing_criteria=missing,
                                  review_flags=tuple(flags))
    return GroupedScoringResult(result, decision, evidence, response.metrics, rubric["guide_version"], review_notes)


def _validate_criterion(group, proposed, evidence, rubric, flags, review_notes):
    bound = evidence.criteria[group]
    ids = tuple(proposed.evidence_ids)
    invalid_fields = []
    if not set(ids) <= set(bound.evidence_ids) or bool(ids) != (bound.coverage == "supported"):
        invalid_fields.append("evidence_ids")
    if proposed.score > bound.maximum or (bound.exact is not None and proposed.score != bound.exact):
        invalid_fields.append("score")
    if invalid_fields:
        raise GroupedScoreValidationError(
            f"Invalid V5 score or evidence selection for {group}.", group, invalid_fields)
    interpretation = proposed.rubric_interpretation
    if interpretation is not None and (
        not interpretation.evidence_ids
        or len(interpretation.evidence_ids) != len(set(interpretation.evidence_ids))
        or not set(interpretation.evidence_ids) <= set(ids)
    ):
        raise GroupedScoreValidationError(
            f"Rubric interpretation for {group} must cite selected eligible evidence.", group, ("rubric_interpretation.evidence_ids",))
    chosen = [evidence.eligible[key] for key in ids]
    if group == "traction" and chosen and all(_cumulative_only(item) for item in chosen) and (
        proposed.score > rubric["policy"]["traction"]["cumulative_users_only_maximum"]
    ):
        raise GroupedScoreValidationError(
            "A high traction score cannot cite only cumulative users.", group, ("score", "evidence_ids"))
    if group == "team" and proposed.score == rubric["scoring"]["maximum"] and not _team_top_anchor_possible(chosen):
        raise GroupedScoreValidationError(
            "Team 5 must cite relevant experience and track-record evidence.", group, ("score", "evidence_ids"))
    if group == "market_focus" and str(proposed.score) not in rubric["criteria"][group]["anchors"]:
        raise GroupedScoreValidationError(
            "Market Focus must use a confirmed market anchor.", group, ("score",))
    if bound.anchor_evidence_ids and not set(ids).intersection(bound.anchor_evidence_ids):
        raise GroupedScoreValidationError(
            "The market-focus score must cite evidence for its applicable anchor.", group, ("evidence_ids",))
    rationale = proposed.rationale
    text_checks = [("rationale", rationale, chosen)]
    if interpretation:
        text_checks.append(("rubric_interpretation.statement", interpretation.statement,
                            [evidence.eligible[key] for key in interpretation.evidence_ids]))
    provisional = False
    for field, text, sources in text_checks:
        citations = re.findall(r"\bev-[a-f0-9]{4,64}(?![a-z0-9])", text, re.I)
        for citation in citations:
            if sum(item.evidence_id.startswith(citation.casefold()) for item in sources) != 1:
                review_notes[f"{group}.{field}"] = "unsupported_reference"
                raise GroupedScoreValidationError(
                    f"Scoring {field} for {group} refers to unselected or ambiguous evidence.", group, (field,))
        outcome = rationale_review(text, tuple(item.number for item in sources if item.number))
        if outcome:
            review_notes[f"{group}.{field}"] = outcome
        if outcome == "unsupported_basis":
            raise GroupedScoreValidationError(
                f"Scoring {field} for {group} contains an uncovered material number with no safe literal match.",
                group, (field,))
        if outcome == "wording_only":
            provisional = True
            if field == "rationale":
                rationale = "Selected eligible evidence: " + " | ".join(item.statement for item in chosen)
            else:
                interpretation = None
    if provisional:
        flags.append(f"{group}: numerical rationale wording quarantined. Review the selected evidence.")
    inferred = tuple(item.evidence_id for item in chosen if item.basis == "inferred")
    if interpretation:
        rationale += " Rubric interpretation: " + interpretation.statement
    if inferred:
        rationale += " Relies on inferred evidence: " + ", ".join(inferred) + "."
        flags.append(f"{group}: scoring relied on deck inference.")
    if any(item.review_required for item in chosen):
        flags.append(f"{group}: cited evidence remains provisional or flagged for review.")
    if bound.coverage == "unresolved":
        flags.append(f"{group}: evidence is unresolved or insufficient for scoring.")
    return GroupedCriterionScore(
        proposed.score, rationale, bound.coverage, ids,
        {item.evidence_id: item.source for item in chosen}, inferred, interpretation,
        "provisional" if provisional else "validated",
    )


def _preliminary_criterion(group, proposed, evidence, rubric, flags, review_notes):
    bound = evidence.criteria[group]
    ids = tuple(key for key in proposed.evidence_ids if key in bound.evidence_ids)
    chosen = [evidence.eligible[key] for key in ids]
    warnings = []
    if ids != tuple(proposed.evidence_ids) or (not ids and bound.evidence_ids):
        warnings.append("Some scorer references were unavailable or unselected. Review the evidence links.")
    score = bound.exact if bound.exact is not None else min(proposed.score, bound.maximum)
    if group == "traction" and chosen and all(_cumulative_only(item) for item in chosen):
        score = min(score, rubric["policy"]["traction"]["cumulative_users_only_maximum"])
    if group == "team" and chosen and score == rubric["scoring"]["maximum"] and not _team_top_anchor_possible(chosen):
        score -= 1
    if group == "market_focus":
        score = max(int(anchor) for anchor in rubric["criteria"][group]["anchors"] if int(anchor) <= score)
    if score != proposed.score:
        warnings.append("The model score was adjusted to the applicable rubric bound.")
    if bound.coverage != "supported":
        warnings.append("No usable criterion evidence. The rubric-defined missing-evidence score applies.")
    rationale = proposed.rationale
    citation = re.findall(r"\bev-[a-f0-9]{4,64}(?![a-z0-9])", rationale, re.I)
    invalid_refs = any(sum(key.startswith(ref.casefold()) for key in ids) != 1 for ref in citation)
    withdrawn_values = {value[0] for fragments in evidence.numerical_withholding.values()
                        for fragment in fragments for value in literal_quantities(fragment)}
    repeats_withheld = any(value[0] in withdrawn_values for value in material_quantities(rationale))
    if invalid_refs or repeats_withheld or rationale_review(rationale, tuple(item.number for item in chosen if item.number)):
        review_notes[f"{group}.rationale"] = "preliminary_review"
        warnings.append("Original rationale retained for audit. Its claims or references need review.")
        rationale = ("Selected evidence: " + " | ".join(item.statement for item in chosen) if chosen
                     else "No usable cited explanation was returned. Review the criterion evidence.")
    if proposed.rubric_interpretation is not None:
        # Keep optional model commentary in the raw response rather than treating it as evidence.
        review_notes[f"{group}.rubric_interpretation"] = "preliminary_review"
    if any(item.review_required for item in chosen):
        warnings.append("Selected deck evidence remains AI-extracted or requires review.")
    flags.extend(f"{group}: {warning}" for warning in warnings)
    return GroupedCriterionScore(
        score, rationale, bound.coverage, ids, {item.evidence_id: item.source for item in chosen},
        tuple(item.evidence_id for item in chosen if item.basis == "inferred"), None, "provisional",
    )
