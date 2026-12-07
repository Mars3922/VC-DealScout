"""Prepare eligible grouped evidence and score the five V5 investment criteria."""

from dataclasses import asdict, dataclass
from datetime import date
from json import dumps
from pathlib import Path
import re
from typing import Literal

from pydantic import model_validator

from .decision import Decision, calculate_decision, load_rubric
from .grouped_evidence import GROUP_SLOTS, ExplicitDeckItem, GroupedModel, GroupedNumericalClaim, InferredDeckItem
from .grouped_normalization import _number_fingerprints
from .grouped_merge import GroupedProfile, GroupName
from .llm_client import OpenRouterClient, RequestMetrics
from .schemas import CriterionScoreValue, NonEmptyText
from .scorer import _current_series_b

_ROOT = Path(__file__).resolve().parents[1]
_RUBRIC = _ROOT / "config/investment_criteria_v5.toml"
_PROMPT = _ROOT / "prompts/scoring_grouped_v5.txt"
_MARKET_SLOTS = {"target_market", "market_priority"}
_GLOBAL = re.compile(r"\b(?:global(?:ly)?|worldwide|world-wide)\b", re.I)
_US = re.compile(r"(?<!\w)(?:U\.?S\.?(?:A\.?)?|United States)(?!\w)")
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


@dataclass(frozen=True, slots=True)
class GroupedScoringEvidence:
    eligible: dict[str, ScoringItem]
    excluded: dict[str, str]
    criteria: dict[str, CriterionInput]
    missing_slots: tuple[str, ...]
    review_flags: tuple[str, ...]


class GroupedScoreProposal(GroupedModel):
    score: CriterionScoreValue
    rationale: NonEmptyText
    evidence_ids: list[NonEmptyText]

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


@dataclass(frozen=True, slots=True)
class GroupedScoringResult:
    scores: dict[str, GroupedCriterionScore]
    decision: Decision
    evidence: GroupedScoringEvidence
    metrics: RequestMetrics
    guide_version: int


def load_v5_rubric(path: str | Path = _RUBRIC) -> dict:
    rubric = load_rubric(path)
    if rubric["guide_version"] != 5 or rubric["criteria"].keys() != GROUP_SLOTS.keys():
        raise ValueError("Expected the five-criterion V5 rubric.")
    limits = (rubric["policy"]["stage_and_round"]["series_b_maximum"],
              rubric["policy"]["traction"]["cumulative_users_only_maximum"],
              rubric["policy"]["market_focus"]["global_without_explicit_us_score"])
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
    if group == "market_focus" and slot not in _MARKET_SLOTS:
        return "Founding or registration context does not establish target market."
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
    quotes = [part for part in number.evidence_components if _number_fingerprints(part) <= stated]
    period = f", {number.reporting_period}" if number.reporting_period else ""
    description = f"{number.metric}: {number.source_expression} ({number.time_basis}{period})."
    return description, number.model_copy(update={"evidence_components": quotes})


def prepare_grouped_scoring(profile: GroupedProfile, rubric: dict) -> GroupedScoringEvidence:
    eligible = {}
    excluded = {}
    observed = set()
    gaps = []
    flags = []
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
                if reason:
                    excluded[key] = reason
                else:
                    eligible[key] = ScoringItem(key, "explicit", slot.form.value,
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
                continue
            source = SourceReference("pitch_deck", identity.source.source_record_id, group, name,
                                     tuple(identity.source.slide_numbers),
                                     tuple(identity.numerical_source.slide_numbers) if identity.numerical_source else (),
                                     candidate.confirmed)
            statement = item.statement
            if number:
                statement, number = _numeric_scoring_view(number)
            eligible[key] = ScoringItem(key, item.basis, statement, source, number, tuple(identity.premise_ids),
                                        item.rationale if isinstance(item, InferredDeckItem) else None,
                                        candidate.review.review_required or not candidate.confirmed)
    for key, item in tuple(eligible.items()):
        if not set(item.premise_ids) <= eligible.keys():
            excluded[key] = "A supporting premise is withheld from the scoring projection."
            del eligible[key]
    criteria = {}
    for group in GROUP_SLOTS:
        items = [item for item in eligible.values() if item.source.group == group]
        coverage = "supported" if items else "unresolved" if group in observed else "missing"
        maximum, exact, note = rubric["scoring"]["maximum"], None, None
        if not items:
            exact = rubric["scoring"]["missing_score"]
        elif group == "stage_and_round" and any(
            item.source.slot == "current_round" and _current_series_b(item.statement) for item in items
        ):
            maximum = rubric["policy"][group]["series_b_maximum"]
            note = "Current Series B maximum."
        elif group == "traction" and all(_cumulative_only(item) for item in items):
            maximum = rubric["policy"][group]["cumulative_users_only_maximum"]
            note = "Provisional cumulative-user-only maximum."
        elif group == "team" and not _team_top_anchor_possible(items):
            maximum = rubric["scoring"]["maximum"] - 1
            note = "The top Team anchor requires relevant experience and a cited track record."
        elif group == "market_focus" and any(_GLOBAL.search(item.statement) for item in items) and not any(
            _US.search(item.statement) for item in items
        ):
            exact = rubric["policy"][group]["global_without_explicit_us_score"]
            note = "Provisional global market without explicit US inclusion."
        criteria[group] = CriterionInput(coverage, tuple(item.evidence_id for item in items), maximum, exact, note)
    return GroupedScoringEvidence(eligible, excluded, criteria, tuple(gaps), tuple(dict.fromkeys(flags)))


def score_grouped_profile(
    profile: GroupedProfile, client: OpenRouterClient, *, rubric_path: str | Path = _RUBRIC,
) -> GroupedScoringResult:
    """Make one text scoring call and apply the versioned verdict rule locally."""
    rubric = load_v5_rubric(rubric_path)
    evidence = prepare_grouped_scoring(profile, rubric)
    packet = {"rubric": rubric, "evidence": {key: asdict(item) for key, item in evidence.eligible.items()},
              "criterion_inputs": {key: asdict(value) for key, value in evidence.criteria.items()},
              "missing_slots": [gap.split(":", 1)[0] for gap in evidence.missing_slots]}
    prompt = _PROMPT.read_text(encoding="utf-8-sig") + "\n\nScoring packet:\n" + dumps(
        packet, ensure_ascii=False, default=lambda value: value.isoformat() if isinstance(value, date) else value.model_dump(mode="json")
    )
    response = client.complete_structured(prompt, GroupedScoreResponse, max_tokens=4096, reasoning_effort="none")
    result = {}
    flags = list(evidence.review_flags)
    for group, proposed in response.content:
        bound = evidence.criteria[group]
        ids = tuple(proposed.evidence_ids)
        if (not set(ids) <= set(bound.evidence_ids)
                or bool(ids) != (bound.coverage == "supported")
                or proposed.score > bound.maximum
                or (bound.exact is not None and proposed.score != bound.exact)):
            raise ValueError(f"Invalid V5 score or evidence selection for {group}.")
        chosen = [evidence.eligible[key] for key in ids]
        if group == "traction" and chosen and all(_cumulative_only(item) for item in chosen) and (
            proposed.score > rubric["policy"]["traction"]["cumulative_users_only_maximum"]
        ):
            raise ValueError("A high traction score cannot cite only cumulative users.")
        if group == "team" and proposed.score == rubric["scoring"]["maximum"] and not _team_top_anchor_possible(chosen):
            raise ValueError("Team 5 must cite relevant experience and track-record evidence.")
        if group == "market_focus" and bound.policy_note and not any(_GLOBAL.search(item.statement) for item in chosen):
            raise ValueError("The global-market anchor must cite evidence of global market focus.")
        inferred = tuple(item.evidence_id for item in chosen if item.basis == "inferred")
        rationale = proposed.rationale
        if inferred:
            rationale += " Relies on inferred evidence: " + ", ".join(inferred) + "."
            flags.append(f"{group}: scoring relied on deck inference.")
        if any(item.review_required for item in chosen):
            flags.append(f"{group}: cited evidence remains provisional or flagged for review.")
        if bound.coverage == "unresolved":
            flags.append(f"{group}: evidence is unresolved or insufficient for scoring.")
        result[group] = GroupedCriterionScore(proposed.score, rationale, bound.coverage, ids,
                                             {item.evidence_id: item.source for item in chosen}, inferred)
    missing = tuple(group for group, item in result.items() if item.coverage == "missing")
    decision = calculate_decision({group: item.score for group, item in result.items()}, rubric,
                                  missing_facts=evidence.missing_slots, missing_criteria=missing,
                                  review_flags=tuple(flags))
    return GroupedScoringResult(result, decision, evidence, response.metrics, rubric["guide_version"])
