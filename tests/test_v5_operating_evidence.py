import json
from pathlib import Path

import pytest

from src.grouped_normalization import normalize_grouped_response
from src.grouped_scoring import (
    GroupedScoreResponse, _numeric_scoring_view, load_v5_rubric, prepare_grouped_scoring, score_grouped_profile,
)
from src.llm_client import Completion
from test_grouped_extraction import as_wire
from test_grouped_normalization import example
from test_grouped_scoring import MockScorer, form_profile


@pytest.mark.parametrize(("expression", "metric", "magnitude", "unit", "currency"), [
    ("15 clients", "clients", "15", "clients", None),
    ("5 advisors", "advisors", "5", "advisors", None),
    ("+20% YoY", "active users", "20", "%", None),
    ("over £100 million", "customer spend", "100", None, "£"),
    ("700 active customers", "active customers", "700", "active customers", None),
])
def test_literal_operating_notation_keeps_units_and_qualifiers(expression, metric, magnitude, unit, currency):
    data = as_wire(example())
    claim = data["groups"]["traction"]["items"][0]["numerical_claim"]
    claim.update(metric=metric, source_expression=expression, evidence_components=[metric, expression],
                 reporting_period=None)
    normalized = normalize_grouped_response(json.dumps(data), 2, allow_legacy=False)
    number = normalized.extraction.groups.traction.items[0].numerical_claim
    assert (number.source_expression, number.magnitude, number.unit, number.currency) == (
        expression, magnitude, unit, currency
    )
    if "over" in expression:
        assert number.scale == "million"


def test_composite_retains_anchored_count_when_another_measure_fails():
    data = as_wire(example())
    traction = data["groups"]["traction"]["items"]
    count = traction[0]
    label = "Cards distributed with over £100,000,000 spent collectively by users"
    count.update(statement="120,000 " + label, slot="customer_adoption")
    count["numerical_claim"].update(metric=label, source_expression="120,000",
                                    evidence_components=[label + ": 120,000"], reporting_period=None)
    invalid = {**count["numerical_claim"], "metric": "spent collectively by users",
               "source_expression": "£100,000,000(tbc)"}
    traction.append({**count, "ref": "invalid-spend", "numerical_claim": invalid})
    r = normalize_grouped_response(json.dumps(data), 2, allow_legacy=False)
    assert [item.ref for item in r.quarantined] == ["invalid-spend"]
    kept = r.extraction.groups.traction.items[0]
    assert kept.statement == count["statement"]
    assert kept.numerical_claim.metric == "Cards distributed"
    projection, claim = _numeric_scoring_view(kept.numerical_claim)
    assert "£100" not in projection and all("£100" not in item for item in claim.evidence_components)


@pytest.mark.parametrize("market", ["International", "International payments", "Cross-border payments",
                                     "Global product"])
def test_product_capability_alone_cannot_score_as_geographic_market(market):
    profile = form_profile([("market_focus", "target_market", market)])
    packet = prepare_grouped_scoring(profile, load_v5_rubric())
    assert packet.criteria["market_focus"].exact == 0
    assert not packet.criteria["market_focus"].evidence_ids


def test_sector_interpretation_must_reference_selected_evidence():
    profile = form_profile([("sector_fit", "company_activity", "Sells billing tools to banks.")])

    class InterpretingScorer(MockScorer):
        def __init__(self, supporting):
            super().__init__()
            self.supporting = supporting

        def complete_structured(self, *args, **kwargs):
            result = super().complete_structured(*args, **kwargs)
            response = result.content.model_dump()
            response["sector_fit"]["rubric_interpretation"] = {
                "statement": "The product is sold to financial institutions.",
                "evidence_ids": [self.supporting or result.content.sector_fit.evidence_ids[0]],
            }
            return Completion(GroupedScoreResponse.model_validate(response), result.metrics)

    passed = score_grouped_profile(profile, InterpretingScorer(None))
    assert passed.scores["sector_fit"].rubric_interpretation is not None
    with pytest.raises(ValueError, match="must cite selected"):
        score_grouped_profile(profile, InterpretingScorer("not-eligible"))


@pytest.mark.parametrize(("deck", "expected"), [("uber", {"tm-1", "tr-1"}), ("Monzo", {"tr_2"})])
def test_saved_tuning_drafts_recover_independent_items(deck, expected):
    origin = Path(__file__).resolve().parents[1] / "results/v5-five-tuning-faba24cc3e" / deck / "run-1"
    f = next(origin.rglob("raw-model-response.txt"), None)
    if f is None:
        pytest.skip("Local tuning records are Git-ignored.")
    data = f.read_bytes()
    result = normalize_grouped_response(data.decode(), 14 if deck == "Monzo" else 13, allow_legacy=False)
    refs = {item.ref for _, group in result.extraction.groups for item in group.items}
    assert expected <= refs
    if deck == "Monzo":
        assert "tr_3" not in refs and "tr_1" in refs
        funded = next(item for item in result.extraction.groups.traction.items if item.ref == "tr_1")
        assert funded.numerical_claim.source_expression == "More than 120,000 people"
    assert f.read_bytes() == data
