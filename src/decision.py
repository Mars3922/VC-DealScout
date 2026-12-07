"""Apply configured weights and thresholds to produce the screening verdict."""

from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
import tomllib
from typing import Mapping

_RUBRIC_PATH = Path(__file__).resolve().parents[1] / "config" / "investment_criteria.toml"


@dataclass(frozen=True, slots=True)
class Decision:
    total: int | Fraction
    threshold_verdict: str
    verdict: str
    override_reasons: tuple[str, ...]
    missing_information: tuple[str, ...]
    review_flags: tuple[str, ...]


def load_rubric(path: str | Path = _RUBRIC_PATH) -> dict:
    with Path(path).open("rb") as stream:
        rubric = tomllib.load(stream)
    criteria = rubric["criteria"]
    if not criteria or any(
        type(item["weight_percent"]) is not int or item["weight_percent"] <= 0
        for item in criteria.values()
    ):
        raise ValueError("Rubric weights must be positive integers.")
    if sum(item["weight_percent"] for item in criteria.values()) != 100:
        raise ValueError("Rubric weights must total 100%.")
    return rubric


def calculate_decision(
    scores: Mapping[str, int],
    rubric: dict,
    *,
    missing_facts: tuple[str, ...] = (),
    missing_criteria: tuple[str, ...] = (),
    review_flags: tuple[str, ...] = (),
) -> Decision:
    criteria = rubric["criteria"]
    scoring = rubric["scoring"]
    if scores.keys() != criteria.keys() or any(
        type(score) is not int or not scoring["minimum"] <= score <= scoring["maximum"]
        for score in scores.values()
    ):
        raise ValueError("Provide an in-range integer score for every configured criterion.")
    missing_rule = rubric["verdict_overrides"].get("missing_information")
    missing_score = missing_rule["criterion_score"] if missing_rule else scoring.get("missing_score", 0)
    if any(scores.get(name) != missing_score for name in missing_criteria):
        raise ValueError("A missing criterion must have the configured missing-evidence score.")
    weighted = sum(scores[name] * item["weight_percent"] for name, item in criteria.items())
    total = Fraction(weighted * scoring["total_maximum"], 100 * scoring["maximum"])
    thresholds = rubric["thresholds"]
    threshold_verdict = "pass"
    if total >= thresholds["advance_minimum"]:
        threshold_verdict = "advance"
    elif total >= thresholds["ask_for_more_minimum"]:
        threshold_verdict = "ask_for_more"

    verdict = threshold_verdict
    reasons = []
    overrides = rubric["verdict_overrides"]
    missing = tuple(dict.fromkeys(
        (missing_facts if not missing_rule or "facts" in missing_rule["applies_to"] else ())
        + (missing_criteria if not missing_rule or "criteria" in missing_rule["applies_to"] else ())
    ))
    sector = overrides["sector_fit"]
    if scores["sector_fit"] <= sector["maximum_score"]:
        verdict = sector["verdict"]
        reasons.append(f"Sector fit scored {scores['sector_fit']} (override threshold: {sector['maximum_score']}).")
    elif missing_rule and verdict == "advance" and missing:
        verdict = missing_rule["maximum_verdict"]
        reasons.append("Required information is missing: " + ", ".join(missing) + ".")
    return Decision(
        int(total) if total.denominator == 1 else total, threshold_verdict, verdict,
        tuple(reasons), missing, tuple(dict.fromkeys(review_flags)),
    )
