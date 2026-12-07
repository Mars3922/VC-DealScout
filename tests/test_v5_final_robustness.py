import json
from pathlib import Path

import pytest

from evaluation.assessments import load_workbook
from src.chart_evidence import chart_source_issue
from src.grouped_normalization import normalize_grouped_response
from src.grouped_scoring import _exclusion, _numeric_scoring_view, prepare_grouped_scoring, score_grouped_profile, load_v5_rubric
from test_grouped_extraction import as_wire
from test_grouped_normalization import example
from test_grouped_scoring import MockScorer, form_profile


def block(text, left, y):
    return {"text": text, "confidence": .99,
            "box_px": [[left, y], [left + 50, y], [left + 50, y + 6], [left, y + 6]]}


def normalized_claim(**changes):
    data = as_wire(example())
    claim = data["groups"]["traction"]["items"][0]["numerical_claim"]
    claim.update(changes)
    extracted = normalize_grouped_response(json.dumps(data), 2, allow_legacy=False)
    return extracted.extraction.groups.traction.items[0].numerical_claim


def test_axis_tick_without_linked_measurement_is_withheld():
    claim = normalized_claim(metric="MRR", source_expression="$120,000",
                             evidence_components=["MRR", "$120,000"], reporting_period=None)
    page = {"width": 400, "height": 400, "blocks": [
        block(text, 10, y) for text, y in zip(("$120,000", "$90,000", "$60,000", "$30,000", "$0"),
                                               (30, 80, 130, 180, 230), strict=True)
    ]}
    assert "axis" in chart_source_issue(claim, [page], "ambiguous")
    page["blocks"].append(block("MRR was $120,000", 150, 300))
    assert chart_source_issue(claim, [page], "corroborated") is None


@pytest.mark.parametrize(("kind", "status", "held"), [
    ("axis_tick", "corroborated", True),
    ("chart_estimate", "corroborated", True),
    ("chart_data_label", "ambiguous", True),
    ("chart_data_label", "corroborated", False),
    ("text", "insufficient", False),
])
def test_distinct_chart_evidence_types(kind, status, held):
    assert bool(chart_source_issue(normalized_claim(source_kind=kind), [], status)) is held


def test_literal_growth_equivalence_preserves_metric_identity():
    claim = normalized_claim(metric="MRR growth", source_expression="5.4 times",
                             evidence_components=["MRR grew 5.4 times", "past 12 months"],
                             reporting_period="past 12 months")
    assert claim.metric == "MRR grew"
    assert claim.evidence_components[0] == "MRR grew 5.4 times"
    data = as_wire(example())
    claim = data["groups"]["traction"]["items"][0]["numerical_claim"]
    claim.update(metric="MRR growth", source_expression="5.4 times",
                 evidence_components=["ARR grew 5.4 times"], reporting_period=None)
    result = normalize_grouped_response(json.dumps(data), 2, allow_legacy=False)
    assert not result.extraction.groups.traction.items


def test_duration_preserves_forecast_and_unit():
    claim = normalized_claim(metric="To be profitable", source_expression="5 months",
                             evidence_components=["5 months", "To be profitable"],
                             reporting_period=None, time_basis="forecast")
    assert (claim.magnitude, claim.unit, claim.time_basis) == ("5", "months", "forecast")
    assert _exclusion("stage_and_round", "round_terms", "5 months to be profitable", claim)


def test_composite_statement_does_not_leak_another_amount_into_scoring():
    spent = normalized_claim(metric="Spent", source_expression="$1.3m",
                             evidence_components=["$1.3m", "Spent in 18 months to reach $1.4m in ARR"],
                             reporting_period="18 months")
    arr = normalized_claim(metric="ARR", source_expression="$1.4m",
                           evidence_components=["$1.4m in ARR"], reporting_period=None)
    statement, isolated = _numeric_scoring_view(spent)
    assert "$1.3m" in statement and "$1.4m" not in statement
    assert all("$1.4m" not in part for part in isolated.evidence_components)
    assert "$1.4m" in _numeric_scoring_view(arr)[0]
    assert "$1.4m" in spent.evidence_components[-1]


def test_team_network_is_not_a_top_anchor_or_a_track_record():
    profile = form_profile([
        ("team", "experience", "Founder previously ran commercial operations."),
        ("team", "track_record", "Access to a pool of excellent engineers."),
    ])
    eligible = prepare_grouped_scoring(profile, load_v5_rubric())
    assert eligible.criteria["team"].maximum == 4
    with pytest.raises(ValueError, match="team"):
        score_grouped_profile(profile, MockScorer({"team": (5, eligible.criteria["team"].evidence_ids)}))


def test_original_tuning_benchmark_if_local():
    source = Path.home() / "Downloads/695 Introduction to AI Applications/Final Project/FromAziz/DealScout_Hand_Scores_Tuning_Set.xlsx"
    if not source.exists():
        pytest.skip("Aziz's local workbook is deliberately excluded from Git.")
    mapping = {"01 Coinbase": "coinbase", "02 Front": "frontapp", "03 Uber": "uber",
               "04 Monzo": "Monzo", "05 Dropbox": "dropbox_clean"}
    result = load_workbook(source, mapping)
    assert [(row["weighted_total"], row["assessment_minutes"], row["verdict"]) for row in result.values()] == [
        (60, 9, "ask_for_more"), (87, 11, "advance"), (35, 8, "pass"),
        (88, 15, "advance"), (61, 13, "ask_for_more"),
    ]
    assert all(not row["facts"] and len(row["criteria"]) == 5 and
               all(item["reason"] for item in row["criteria"].values()) for row in result.values())


def test_hand_score_reconciles_with_cached_summary():
    from evaluation.assessments import _load_hand_score

    values = {"A1": "DEALSCOUT HAND SCORING", "C4": "synthetic.pdf", "G4": "Tuning set",
              "D5": "Minutes", "C5": "46361", "E5": "7", "G14": "60", "F15": "Ask for more"}
    labels = ("Sector fit", "Stage and round", "Traction", "Team", "Market focus")
    weights = (25, 15, 20, 25, 15)
    for row, (label, weight) in enumerate(zip(labels, weights, strict=True), 9):
        values.update({f"B{row}": label, f"C{row}": "Synthetic reason", f"D{row}": "No",
                       f"E{row}": str(weight), f"F{row}": "3", f"G{row}": str(3 * weight / 5)})
    rules = {f"C{row}": str(weight) for row, weight in enumerate(weights, 17)}
    rules.update({"C23": "80", "C24": "60", "C25": "1"})
    summary = {f"{col}5": "3" for col in "FGHIJ"}
    summary.update({"D5": "synthetic.pdf", "K5": "60", "L5": "0", "M5": "Ask for more", "N5": "7"})
    record = _load_hand_score("Synthetic", values, rules, summary)
    assert record["verdict"] == "ask_for_more" and record["assessment_minutes"] == 7
    assert record["criteria"]["team"]["reason"] == "Synthetic reason"
    summary["N5"] = "8"
    with pytest.raises(ValueError, match="differ from the Summary"):
        _load_hand_score("Synthetic", values, rules, summary)
