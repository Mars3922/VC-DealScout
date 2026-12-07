import json

import pytest

from src.decision import calculate_decision, load_rubric
from src.grouped_merge import GroupedApplicationForm, GroupedFormItem, merge_grouped_profile
from src.grouped_scoring import load_v5_rubric, prepare_grouped_scoring, score_grouped_profile
from src.grouped_verification import verify_grouped_evidence
from src.llm_client import Completion, RequestMetrics
from test_grouped_verification_merge import fixture, id_for


def form_profile(entries):
    form = GroupedApplicationForm(source_record_id="test-form", company_name="Test",
                                  items=[GroupedFormItem(group=group, slot=slot, value=value)
                                         for group, slot, value in entries])
    return merge_grouped_profile(form)


class MockScorer:
    def __init__(self, choices=None):
        self.choices = choices or {}
        self.calls = 0
        self.packet = None

    def complete_structured(self, prompt, schema, *, max_tokens, reasoning_effort):
        assert max_tokens == 4096 and reasoning_effort == "none"
        self.calls += 1
        self.packet = json.loads(prompt.split("\nScoring packet:\n")[1])
        assert "benchmark" not in json.dumps(self.packet).casefold()
        result = {}
        for group, data in self.packet["criterion_inputs"].items():
            default = data["exact"] if data["exact"] is not None else data["maximum"]
            score, ids = self.choices.get(group, (default, data["evidence_ids"]))
            result[group] = {"score": score, "rationale": "Mock rubric assessment.", "evidence_ids": ids}
        return Completion(schema.model_validate(result), RequestMetrics("deepseek/deepseek-v4.1-flash", 1, 1, 0, 0))


def test_eligible_inference_sources_and_unresolved_market_conflicts():
    deck = fixture(numeric=False)
    verification = verify_grouped_evidence("unused.pdf", deck)
    profile = merge_grouped_profile(GroupedApplicationForm(source_record_id="form", company_name="", items=[]),
                                    deck, verification)
    result = score_grouped_profile(profile, MockScorer())
    sector = result.scores["sector_fit"]
    inferred = id_for(deck, "segment")
    assert sector.inferred_ids == (inferred,) and "Relies on inferred evidence" in sector.rationale
    assert sector.sources[inferred].slides == (1,)
    assert result.evidence.eligible[inferred].premise_ids == (id_for(deck, "customers"),)
    blocked = verify_grouped_evidence("unused.pdf", deck, withheld_ids=frozenset({id_for(deck, "customers")}))
    profile = merge_grouped_profile(profile.original_form, deck, blocked)
    scorer = MockScorer()
    result = score_grouped_profile(profile, scorer)
    assert inferred in result.evidence.excluded and inferred not in scorer.packet["evidence"]
    assert result.scores["sector_fit"].coverage == "unresolved"
    with pytest.raises(ValueError, match="evidence selection"):
        score_grouped_profile(profile, MockScorer({"sector_fit": (5, [inferred])}))


@pytest.mark.parametrize(("slot", "text", "expected"), [
    ("transaction_volume", "Actual GMV grew from $2M to $5M.", 5),
    ("revenue", "Actual recurring revenue doubled year over year.", 5),
    ("active_users", "Monthly active users grew 40% with retained cohorts and engagement.", 5),
    ("cumulative_users", "Total registered users are 2 million.", 1),
    ("other_traction", "Total users are 2 million.", 1),
    ("forecast", "Projected transaction volume next year is $5M.", 0),
    ("growth", "We project 200% growth next year.", 0),
])
def test_traction_policy_and_prompt_contract(slot, text, expected):
    profile = form_profile([("traction", slot, text)])
    scorer = MockScorer()
    result = score_grouped_profile(profile, scorer)
    assert result.scores["traction"].score == expected
    if not expected:
        assert not result.scores["traction"].evidence_ids
        assert text not in json.dumps(scorer.packet)
    if expected == 1:
        ids = result.scores["traction"].evidence_ids
        with pytest.raises(ValueError, match="traction"):
            score_grouped_profile(profile, MockScorer({"traction": (5, ids)}))


def test_current_series_b_cap_uses_current_round_and_rejects_above_cap():
    current = form_profile([("stage_and_round", "current_round", "Raising Series B")])
    result = score_grouped_profile(current, MockScorer())
    assert result.scores["stage_and_round"].score == 3
    with pytest.raises(ValueError, match="stage_and_round"):
        score_grouped_profile(current, MockScorer({"stage_and_round": (
            4, result.scores["stage_and_round"].evidence_ids,
        )}))
    prior = form_profile([("stage_and_round", "prior_funding", "Series B in 2022")])
    assert prepare_grouped_scoring(prior, load_v5_rubric()).criteria["stage_and_round"].maximum == 5


def test_market_focus_uses_form_target_and_preserves_disagreement():
    deck = fixture(numeric=False)
    from dataclasses import replace
    from src.grouped_evidence import GroupedDeckExtraction, build_evidence_index
    data = deck.extracted.model_dump()
    data["groups"]["market_focus"] = {"items": [
        {"basis": "explicit", "slot": "target_market", "ref": "us", "statement": "United States",
         "slide_numbers": [1], "numerical_claim": None},
        {"basis": "explicit", "slot": "market_priority", "ref": "priority", "statement": "US first.",
         "slide_numbers": [1], "numerical_claim": None},
        {"basis": "explicit", "slot": "founding_location", "ref": "home", "statement": "California",
         "slide_numbers": [1], "numerical_claim": None},
    ], "gaps": []}
    extracted = GroupedDeckExtraction.model_validate(data)
    deck = replace(deck, extracted=extracted, evidence_index=build_evidence_index(extracted, deck.source_record_id))
    form = form_profile([("market_focus", "target_market", "Global market")]).original_form
    profile = merge_grouped_profile(form, deck, verify_grouped_evidence("unused.pdf", deck))
    result = score_grouped_profile(profile, MockScorer())
    market = result.scores["market_focus"]
    assert market.score == 4 and all(item.kind == "application_form" for item in market.sources.values())
    assert {id_for(deck, ref) for ref in ("us", "priority", "home")} <= result.evidence.excluded.keys()
    assert any("unresolved form/deck conflict" in flag for flag in result.decision.review_flags)
    assert profile.original_extraction == deck


@pytest.mark.parametrize(("target", "score"), [
    ("Global, explicitly including the US", 5),
    ("Europe first, US later", 3),
    ("Only France and Spain", 1),
])
def test_market_anchor_context_passed_to_scorer(target, score):
    profile = form_profile([("market_focus", "target_market", target)])
    inputs = prepare_grouped_scoring(profile, load_v5_rubric())
    scorer = MockScorer({"market_focus": (score, inputs.criteria["market_focus"].evidence_ids)})
    result = score_grouped_profile(profile, scorer)
    assert result.scores["market_focus"].score == score
    assert scorer.packet["rubric"]["criteria"]["market_focus"]["anchors"][str(score)]


@pytest.mark.parametrize(("values", "total", "verdict"), [
    ((4, 4, 4, 4, 4), 80, "advance"),
    ((4, 4, 3, 4, 5), 79, "ask_for_more"),
    ((3, 3, 3, 3, 3), 60, "ask_for_more"),
    ((3, 3, 2, 3, 4), 59, "pass"),
    ((1, 5, 5, 5, 5), 80, "pass"),
    ((0, 5, 5, 5, 5), 75, "pass"),
])
def test_thresholds_weighting_and_sector_override(values, total, verdict):
    rubric = load_v5_rubric()
    scores = dict(zip(rubric["criteria"], values))
    result = calculate_decision(scores, rubric)
    assert result.total == total and result.verdict == verdict
    assert bool(result.override_reasons) == (values[0] in {0, 1})


def test_missing_criterion_reports_zero_without_capping_advance_and_v3_keeps_its_rule():
    profile = form_profile([
        ("sector_fit", "sector", "Enterprise AI"), ("stage_and_round", "current_round", "Series A"),
        ("traction", "revenue", "Actual recurring revenue doubled"),
        ("team", "experience", "Founders have relevant business and technical operating experience."),
        ("team", "track_record", "The CTO shipped billing products and the CEO grew sales."),
    ])
    result = score_grouped_profile(profile, MockScorer())
    assert result.scores["market_focus"].score == 0
    assert result.decision.missing_information == ("market_focus",)
    assert result.decision.total == 85 and result.decision.verdict == "advance"
    prior = calculate_decision({group: score.score for group, score in result.scores.items()},
                               load_rubric(), missing_criteria=("market_focus",))
    assert prior.verdict == "ask_for_more"


def test_high_traction_score_must_cite_more_than_cumulative_users():
    profile = form_profile([
        ("traction", "cumulative_users", "One million registrations."),
        ("traction", "active_users", "Monthly active users doubled."),
    ])
    prepared = prepare_grouped_scoring(profile, load_v5_rubric())
    cumulative = [key for key, item in prepared.eligible.items() if item.source.slot == "cumulative_users"]
    with pytest.raises(ValueError, match="cannot cite only cumulative"):
        score_grouped_profile(profile, MockScorer({"traction": (5, cumulative)}))


def test_structured_forecast_and_dependent_inference_are_held_from_packet():
    from dataclasses import replace
    from src.grouped_evidence import GroupedDeckExtraction, build_evidence_index

    deck = fixture()
    raw = deck.extracted.model_dump()
    claim = raw["groups"]["traction"]["items"][0]["numerical_claim"]
    claim["time_basis"] = "forecast"
    claim["evidence_components"] = ["FY 2025 transaction volume forecast $5M"]
    extracted = GroupedDeckExtraction.model_validate(raw)
    deck = replace(deck, extracted=extracted, evidence_index=build_evidence_index(extracted, deck.source_record_id))
    verification = verify_grouped_evidence("unused.pdf", deck)
    form = GroupedApplicationForm(source_record_id="form", company_name="", items=[])
    scoring = MockScorer()
    result = score_grouped_profile(merge_grouped_profile(form, deck, verification), scoring)
    assert {id_for(deck, ref) for ref in ("volume", "segment")} <= result.evidence.excluded.keys()
    assert id_for(deck, "pilot") in result.evidence.eligible
    assert "$5M" not in json.dumps(scoring.packet)


@pytest.mark.parametrize(("entries", "expected"), [
    ([("target_market", "US is the primary market")], 5),
    ([("target_market", "Currently serving paying customers in the United States")], 5),
    ([("target_market", "Global, explicitly including the US")], 5),
    ([("target_market", "Global target including Europe, the US, and Asia")], 5),
    ([("target_market", "Global target market")], 4),
    ([("target_market", "Global target market"), ("market_priority", "US is a future expansion market")], 3),
    ([("target_market", "The U.S. is a secondary market")], 3),
    ([("target_market", "Global target market"),
      ("market_priority", "Additional capital will allow us to expand into Europe, the US, and Asia.")], 3),
    ([("target_market", "Incorporated in Delaware and headquartered in the US")], 0),
    ([("target_market", "Founders are American")], 0),
    ([("target_market", "International")], 0),
])
def test_market_policy_distinguishes_actual_future_and_context(entries, expected):
    profile = form_profile([("market_focus", slot, value) for slot, value in entries])
    prepared = prepare_grouped_scoring(profile, load_v5_rubric())
    assert prepared.criteria["market_focus"].exact == expected


def test_future_market_score_requires_citing_future_us_evidence():
    profile = form_profile([
        ("market_focus", "target_market", "Global market"),
        ("market_focus", "market_priority", "Later expansion into the US"),
    ])
    prepared = prepare_grouped_scoring(profile, load_v5_rubric())
    global_ids = [key for key, item in prepared.eligible.items() if item.source.slot == "target_market"]
    with pytest.raises(ValueError, match="applicable anchor"):
        score_grouped_profile(profile, MockScorer({"market_focus": (3, global_ids)}))


def test_non_revenue_traction_can_reach_five_but_forecasts_cannot():
    profile = form_profile([
        ("traction", "active_users", "No revenue. Weekly active users rose from 500 to 2,000 over the last year."),
        ("traction", "retention", "Actual quarterly customer retention is 92%."),
        ("traction", "forecast", "Forecast revenue of $2M next year."),
    ])
    client = MockScorer()
    result = score_grouped_profile(profile, client)
    assert result.scores["traction"].score == 5
    assert "$2M" not in json.dumps(client.packet)
    assert client.packet["rubric"]["policy"]["traction"]["cumulative_users_policy_status"] == "confirmed"

def test_market_disallows_unlisted_intermediate_anchor():
    profile = form_profile([("market_focus", "target_market", "Sales in Spain and Italy.")])
    prepared = prepare_grouped_scoring(profile, load_v5_rubric())
    with pytest.raises(ValueError, match="confirmed market anchor"):
        score_grouped_profile(profile, MockScorer({"market_focus": (
            2, prepared.criteria["market_focus"].evidence_ids,
        )}))
