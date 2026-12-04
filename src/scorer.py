"""Assess verified evidence against the investment rubric on a 0–5 scale."""

from dataclasses import asdict, dataclass
from json import dumps
from pathlib import Path
import re
from typing import Literal

from pydantic import BaseModel

from .decision import load_rubric
from .llm_client import OpenRouterClient, RequestMetrics
from .profile_merge import ProfileField
from .schemas import CriterionScoreValue, DeckFacts, NonEmptyText, SlideNumber
from .verifier import FieldReview

_PROMPT = Path(__file__).resolve().parents[1] / "prompts" / "scoring.txt"
_FORM_PROMPT = _PROMPT.with_name("scoring_application.txt")
_FIELDS_BY_CRITERION = {
    "sector_fit": ("sector", "company_description"),
    "stage_and_round": ("round", "company_description", "business_model", "traction"),
    "traction": ("traction",),
    "team": ("team",),
    "market_focus": ("market_and_geography",),
}
_STANDALONE_CLAUSE = re.compile(r";\s*|(?<=[.!?])\s+|\n+")
_UNSTATED_GEOGRAPHY = re.compile(r"\bgeography\s*:\s*not in deck\b", re.IGNORECASE)
_SLIDE_MENTION = re.compile(r"\bSlide (\d+)\b", re.IGNORECASE)
_QUOTED_STATEMENT = re.compile(r"^\s*(?:says|states:?|shows)\s+(['\"])(.*?)\1")
_FOLLOWING_QUOTE = re.compile(r"^\s*(?:,\s*)?(?:and\s+)?(['\"])(.*?)\1")
_CLAIM_LABEL = re.compile(r"^(?:historical results|forecasts, targets, and estimates):\s*", re.IGNORECASE)
_CURRENT_SERIES = re.compile(r"\bseries\s+([a-z])\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class EligibleEvidence:
    evidence_id: str
    field: str
    claim: str
    slides: tuple[int, ...]
    please_verify: bool


@dataclass(frozen=True, slots=True)
class ProfileEvidence(EligibleEvidence):
    source: str
    confirmed_by_user: bool
    form_field: str | None
    numerical_claim_index: int | None = None


@dataclass(frozen=True, slots=True)
class EvidencePreparation:
    eligible: tuple[EligibleEvidence, ...]
    excluded: tuple[tuple[str, str], ...]
    missing_facts: tuple[str, ...]


class ProposedScore(BaseModel):
    score: CriterionScoreValue
    reason: NonEmptyText
    slide_numbers: list[SlideNumber]
    evidence_ids: list[str]
    evidence_status: Literal["supported", "missing", "unresolved"]


class ProposedScores(BaseModel):
    sector_fit: ProposedScore
    stage_and_round: ProposedScore
    traction: ProposedScore
    team: ProposedScore
    market_focus: ProposedScore


@dataclass(frozen=True, slots=True)
class ScoreResult:
    scores: ProposedScores
    evidence: EvidencePreparation
    metrics: RequestMetrics
    missing_criteria: tuple[str, ...]
    unresolved_criteria: tuple[str, ...]
    review_flags: tuple[str, ...]


def _normalized_claim(text: str) -> str:
    text = " ".join(text.casefold().split()).strip(" .,:;")
    return re.sub(r"\s*/\s*", "/", text)


def _source_quotes(finding: dict) -> list[tuple[int, str]]:
    if "source_evidence" in finding:
        return [(item["slide_number"], item["quote"]) for item in finding["source_evidence"]]

    # Legacy records only qualify when a slide is explicitly followed by a
    # quotation. Ignore unquoted paraphrases and general statements of support.
    text = finding.get("supporting_evidence", "")
    mentions = list(_SLIDE_MENTION.finditer(text))
    quotes = []
    for index, mention in enumerate(mentions):
        end = mentions[index + 1].start() if index + 1 < len(mentions) else len(text)
        chunk = text[mention.end():end]
        match = _QUOTED_STATEMENT.match(chunk)
        while match:
            quotes.append((int(mention[1]), match[2]))
            chunk = chunk[match.end():]
            match = _FOLLOWING_QUOTE.match(chunk)
    return quotes


def prepare_scoring_evidence(
    facts: DeckFacts, reviews: list[dict] | tuple[FieldReview, ...]
) -> EvidencePreparation:
    """Accept current reviews or archived review rows without re-verifying them."""
    by_field = {}
    for row in reviews:
        review = asdict(row) if isinstance(row, FieldReview) else row
        name = review["field"]
        if name not in DeckFacts.model_fields or name in by_field:
            raise ValueError("Verification rows contain an unknown or duplicate field.")
        by_field[name] = review

    eligible = []
    excluded = []
    missing = []
    for name in DeckFacts.model_fields:
        fact = getattr(facts, name)
        if fact.evidence.status == "not_in_deck":
            missing.append(name)
            continue
        if name == "market_and_geography" and _UNSTATED_GEOGRAPHY.search(fact.value):
            missing.append("geography")
        review = by_field.get(name, {})
        status = review.get("status", "unresolved")
        finding = review.get("model_finding") or {}
        original = set(fact.evidence.slide_numbers)
        valid = set(review.get("valid_citations", ()))
        supporting = set(finding.get("supporting_slides", ()))
        review_flag = bool(fact.evidence.please_verify or review.get("please_verify"))
        if review.get("invalid_citations") or not supporting or not supporting <= original & valid:
            excluded.append((name, "Missing or invalid supporting citations in the verification record."))
            continue
        if status == "model_supported" and finding.get("assessment") == "supported" and not (
            review.get("discrepancies") or finding.get("unsupported_claims")
            or any(pair["outcome"] != "match" for pair in review.get("comparisons", ()))
        ):
            eligible.append(EligibleEvidence(f"{name}:1", name, fact.value, tuple(sorted(supporting)), review_flag))
            continue

        # Salvage only standalone original clauses that match an explicit quote.
        excluded.append((name, f"Excluded as a whole ({status}); only independently linked clauses can be used."))
        if status not in {"partially_supported", "contradictory_evidence"}:
            continue
        disputed_claims = [_normalized_claim(claim) for claim in finding.get("unsupported_claims", ())]
        disputed_claims += [
            _normalized_claim(pair["claim_expression"]) for pair in review.get("comparisons", ())
            if pair["outcome"] != "match"
        ]
        quotes = _source_quotes(finding)
        for index, clause in enumerate(_STANDALONE_CLAUSE.split(fact.value), start=1):
            candidate = _normalized_claim(_CLAIM_LABEL.sub("", clause))
            if not candidate or any(
                fragment and (fragment in candidate or candidate in fragment) for fragment in disputed_claims
            ):
                continue
            cited = {
                slide for slide, quote in quotes
                if slide in supporting and _normalized_claim(quote) == candidate
            }
            if cited:
                eligible.append(EligibleEvidence(
                    f"{name}:{index}", name, clause, tuple(sorted(cited)),
                    review_flag or any(character.isdigit() for character in clause),
                ))
    return EvidencePreparation(tuple(eligible), tuple(excluded), tuple(missing))


def _current_series_b(claim: str) -> bool:
    current = re.split(r"\b(?:prior(?: fundraising)?|previously|former|last)\b", claim, maxsplit=1, flags=re.I)[0]
    stages = {item.casefold() for item in _CURRENT_SERIES.findall(current)}
    return stages == {"b"} and not re.search(r"\b(?:targeting|plans? to|may|possible)\b", current, re.I)


def score_investment(
    facts: DeckFacts,
    reviews: list[dict] | tuple[FieldReview, ...],
    client: OpenRouterClient,
    *,
    rubric: dict | None = None,
) -> ScoreResult:
    """Score eligible text only and validate the returned evidence references."""
    rubric = load_rubric() if rubric is None else rubric
    return _score_evidence(prepare_scoring_evidence(facts, reviews), client, rubric)


def _deck_scoring_prose(value: str, field: str) -> str:
    """Keep qualitative deck evidence. Numerical evidence uses the claim channel."""
    clauses = re.split(r"(?<=[.!?;])\s+|,\s+(?!\d{3}\b)", value)
    usable = []
    for clause in clauses:
        if re.search(r"\d|\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten)\b", clause, re.I):
            continue
        if field == "team" and re.search(
            r"\b(?:payroll|support agents?|burn|fast iteration|product lines?)\b", clause, re.I
        ):
            continue
        if field == "traction" and re.search(
            r"\b(?:forecast|project(?:ed|ion|ions)|target|estimate|to be profitable)\b", clause, re.I
        ):
            continue
        if clause.strip():
            usable.append(clause.strip())
    return " ".join(usable)


def _partial_application_evidence(rows: dict[str, ProfileField]) -> dict[str, str]:
    """Identify gaps in existing fields without modifying the merged profile."""
    partial = {}
    team = rows["team"].value
    if team and not re.search(
        r"\b(?:experience[d]?|backgrounds?|track record|previously|former(?:ly)?|worked|led|built|"
        r"launched|served as|founded|exited|scaled|alumn[ui]|years? (?:at|in|as))\b", team, re.I,
    ):
        partial["team"] = "Founding-team experience or track record is missing."

    model = rows["business_model"].value
    if model and not re.search(
        r"\b(?:monetiz\w*|revenue (?:model|streams?|from)|subscriptions?|licen[cs](?:e[sd]?|ing)|"
        r"commissions?|take rate|fees?|pricing|charges?|paid (?:plans?|tiers?|subscriptions?)|"
        r"advertising|freemium|royalties|usage.based billing|pay.per.use|sells?|pay(?:s|ing)? for)\b", model, re.I,
    ):
        partial["business_model"] = "Monetization is missing from the product description."

    geography = rows["founding_geography"]
    if geography.value:
        registration = re.compile(r"\b(?:incorporat\w*|register\w*|registration|llc|entity filing)\b", re.I)
        founding = re.compile(r"\b(?:founded|started|established|originated)\s+(?:in|at)\s+"
                              + re.escape(geography.value.strip().strip(".")) + r"\b", re.I)
        context = (geography.value, *(
            row.deck_value or "" for row in rows.values()
            if set(geography.deck_slides).intersection(row.deck_slides)
        ))
        registration_only = any(registration.search(text) for text in context) and not any(
            founding.search(text) for text in context
        )
        if registration.search(geography.value) or (geography.source == "pitch_deck" and registration_only):
            partial["founding_geography"] = "Legal registration alone does not establish founding geography."
    return partial


def score_application(
    profile: tuple[ProfileField, ...], client: OpenRouterClient, *, rubric: dict,
) -> ScoreResult:
    """Build source-aware evidence items without filtering extracted facts out."""
    rows = {row.name: row for row in profile}
    geography = rows["founding_geography"]
    partial = _partial_application_evidence(rows)
    missing = [field for field in DeckFacts.model_fields if not rows[field].value or field in partial]
    if not geography.value or "founding_geography" in partial:
        missing.append("geography")
    eligible = []
    exclusions = list(partial.items())
    for row in profile:
        if not row.value or row.name == "company_name" or row.name in partial:
            continue
        field = "market_and_geography" if row.name == "founding_geography" else row.name
        form_reference = row.name if row.source == "application_form" or row.confirmed_by_user else None
        value = row.value
        if row.source == "pitch_deck":
            value = _deck_scoring_prose(value, row.name)
            blocked = {finding.claim_index for finding in row.ocr_findings
                       if finding.status == "potential_contradiction"}
            for item in row.numerical_claims:
                index = item.diagnostic.claim_index
                claim = item.claim
                reason = None
                if index in blocked and not row.confirmed_by_user:
                    reason = "potential OCR contradiction"
                elif item.diagnostic.semantic_flags:
                    reason = "semantic review"
                elif row.name == "traction" and claim.time_basis == "forecast":
                    reason = "forecast excluded from historical traction"
                if reason:
                    exclusions.append((row.name, f"Numerical claim {index} held for {reason}."))
                    continue
                if row.conflict:
                    continue
                annotations = [claim.time_basis]
                if claim.reporting_period:
                    annotations.append(claim.reporting_period)
                evidence = f"{claim.metric}: {claim.source_expression} ({', '.join(annotations)}). "
                evidence += "Source wording: " + " | ".join(claim.evidence_components)
                eligible.append(ProfileEvidence(
                    f"{row.name}:number:{item.diagnostic.claim_index}", field, evidence,
                    tuple(claim.slide_numbers), True, "pitch_deck", False, None,
                    numerical_claim_index=item.diagnostic.claim_index,
                ))
        if value:
            eligible.append(ProfileEvidence(
                f"{row.name}:1", field,
                f"Founding geography: {value}" if row.name == "founding_geography" else value,
                row.supporting_slides, row.needs_review, row.source, row.confirmed_by_user,
                form_reference,
            ))
    return _score_evidence(EvidencePreparation(tuple(eligible), tuple(exclusions), tuple(missing)),
                           client, rubric, application=True)


def _score_evidence(
    evidence: EvidencePreparation, client: OpenRouterClient, rubric: dict, *, application=False,
) -> ScoreResult:
    if rubric["criteria"].keys() != ProposedScores.model_fields.keys():
        raise ValueError("The configured rubric does not match the scoring schema.")
    by_id = {item.evidence_id: item for item in evidence.eligible}
    allowed = {}
    expected = {}
    for criterion, fields in _FIELDS_BY_CRITERION.items():
        ids = [item.evidence_id for item in evidence.eligible if item.field in fields and (
            not isinstance(item, ProfileEvidence) or item.numerical_claim_index is None or item.field == fields[0]
        )]
        if criterion == "market_focus" and "geography" in evidence.missing_facts:
            expected[criterion] = "missing"
        elif any(by_id[item_id].field == fields[0] for item_id in ids):
            expected[criterion] = "supported"
        elif fields[0] in evidence.missing_facts:
            expected[criterion] = "missing"
        else:
            expected[criterion] = "unresolved"
        allowed[criterion] = ids if expected[criterion] == "supported" else []
    packet = {
        "rubric": rubric,
        "eligible_evidence": [asdict(item) for item in evidence.eligible],
        "excluded_fields": [name for name, _ in evidence.excluded],
        "missing_facts": evidence.missing_facts,
        "criteria_inputs": {
            name: {"evidence_ids": allowed[name], "expected_evidence_status": expected[name]}
            for name in allowed
        },
    }
    prompt = (_FORM_PROMPT if application else _PROMPT).read_text(encoding="utf-8")
    prompt += "\n\nScoring input (JSON):\n" + dumps(packet, ensure_ascii=False, default=str)
    completion = client.complete_structured(
        prompt, ProposedScores, reasoning_effort="none" if application else "low", max_tokens=4096
    )
    review_flags = []
    for criterion, fields in _FIELDS_BY_CRITERION.items():
        score = getattr(completion.content, criterion)
        ids = set(score.evidence_ids)
        citations = set(score.slide_numbers)
        if score.evidence_status != expected[criterion] or not ids <= set(allowed[criterion]):
            raise ValueError(f"{criterion} used unavailable evidence or returned an incorrect evidence status.")
        if score.evidence_status != "supported":
            if score.score != rubric["verdict_overrides"]["missing_information"]["criterion_score"] or ids or citations:
                raise ValueError(f"{criterion} must score zero without eligible evidence.")
            continue
        if not any(by_id[item_id].field == fields[0] for item_id in ids):
            raise ValueError(f"{criterion} does not cite its required evidence field.")
        available_slides = {number for item_id in ids for number in by_id[item_id].slides}
        if (not application and not citations) or not citations <= available_slides or any(
            (not application or by_id[item_id].slides) and not citations.intersection(by_id[item_id].slides)
            for item_id in ids
        ):
            raise ValueError(f"{criterion} citations do not support its selected evidence IDs.")
        if any(by_id[item_id].please_verify for item_id in ids):
            review_flags.append(f"{criterion} uses provisional evidence requiring manual review.")
        if criterion == "stage_and_round" and any(
            by_id[item_id].field == "round" and _current_series_b(by_id[item_id].claim)
            for item_id in ids
        ):
            anchors = rubric["criteria"][criterion]["anchors"]
            series_b_score = next((int(value) for value, label in anchors.items()
                                   if _normalized_claim(label) == "series b"), None)
            if series_b_score is not None and score.score != series_b_score:
                raise ValueError("Stage and round did not use the configured Series B anchor.")

    for name, reason in evidence.excluded:
        review_flags.append(f"{name}: {reason}")
    return ScoreResult(
        completion.content, evidence, completion.metrics,
        tuple(name for name, status in expected.items() if status == "missing"),
        tuple(name for name, status in expected.items() if status == "unresolved"),
        tuple(review_flags),
    )
