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
    ("transaction_volume", "Actual GMV sustained significant growth.", 5),
    ("revenue", "Actual recurring revenue doubled year over year.", 5),
    ("active_users", "Monthly active users grew with retained cohorts and engagement.", 5),
    ("cumulative_users", "Total registered users were reported.", 1),
    ("other_traction", "Total users were reported.", 1),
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
        ("traction", "cumulative_users", "Cumulative registrations were reported."),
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


@pytest.mark.parametrize("prose", [
    "ARR reached $1.2M.", "Revenue grew 40%.", "Customer churn was negative 3%.",
    "The company has 48 customers.", "Transaction volume reached 850,000.",
    "Raised EUR 10 million.", "Teams handled 125 shared inboxes.", "Two advisors joined.",
])
def test_material_numerical_prose_is_detected(prose):
    from src.numerical_coverage import material_quantities

    assert material_quantities(prose)


def test_incidental_numbers_are_not_withheld():
    from src.numerical_coverage import remove_numeric_clauses

    sentence = "Studio 54 makes B2B tools. See slide 9. Founded in 2018. Score 4/5 under Series 1."
    assert remove_numeric_clauses(sentence) == (sentence, ())


def test_partial_numerical_prose_is_withheld_from_merge_and_inference_packet():
    from dataclasses import replace
    from src.grouped_evidence import GroupedDeckExtraction, build_evidence_index

    deck = fixture(numeric=False)
    raw = deck.extracted.model_dump()
    group = raw["groups"]["sector_fit"]["items"]
    group[0]["statement"] = "Utilities buy the product. It has 48 customers."
    group[1]["rationale"] = "The company converted 25% of leads."
    evidence = GroupedDeckExtraction.model_validate(raw)
    deck = replace(deck, extracted=evidence, evidence_index=build_evidence_index(evidence, deck.source_record_id))
    form = form_profile([("traction", "revenue", "It sells subscriptions. ARR reached $2M.")]).original_form
    profile = merge_grouped_profile(form, deck, verify_grouped_evidence("unused.pdf", deck))
    scorer = MockScorer()
    result = score_grouped_profile(profile, scorer)
    key = id_for(deck, "customers")
    assert result.evidence.eligible[key].statement == "Utilities buy the product."
    assert result.evidence.eligible[key].review_required
    assert result.evidence.numerical_withholding[key] == ("It has 48 customers.",)
    assert id_for(deck, "segment") in result.evidence.excluded
    assert all(value not in json.dumps(scorer.packet) for value in ("48 customers", "25%", "$2M", "$5M"))
    assert "It sells subscriptions." in json.dumps(scorer.packet)
    assert profile.original_extraction.extracted.groups.sector_fit.items[0].statement.endswith("48 customers.")


@pytest.mark.parametrize("field", ["rationale", "rubric_interpretation.statement"])
def test_scorer_cannot_reintroduce_withheld_numbers(field):
    class LeakingScorer(MockScorer):
        def complete_structured(self, prompt, schema, **kwargs):
            original = super().complete_structured(prompt, schema, **kwargs)
            content = original.content.model_dump()
            proposal = content["traction"]
            if field == "rationale":
                proposal["rationale"] = "Traction is strong because monthly user churn is -3%."
            else:
                proposal["rubric_interpretation"] = {
                    "statement": "Monthly user churn is -3%.", "evidence_ids": proposal["evidence_ids"],
                }
            return Completion(schema.model_validate(content), original.metrics)

    profile = form_profile([("traction", "retention", "Customers renew. Monthly user churn is -3%.")])
    with pytest.raises(ValueError, match="uncovered material number") as error:
        score_grouped_profile(profile, LeakingScorer())
    assert error.value.fields == (f"traction.{field}",)


def test_rationale_links_amount_to_metric_and_preserves_sign_period(monkeypatch):
    from src.numerical_coverage import uncovered_rationale

    deck = fixture()
    claim = deck.extracted.groups.traction.items[0].numerical_claim
    assert not uncovered_rationale("FY 2025 transaction volume was $5M.", (claim,))
    assert uncovered_rationale("Revenue was $5M.", (claim,))
    assert uncovered_rationale("FY 2024 transaction volume was $5M.", (claim,))
    assert uncovered_rationale("Transaction volume was negative $5M.", (claim,))


def test_structured_number_needs_a_verification_record_and_stays_provisional(monkeypatch):
    deck = fixture()
    form = form_profile([]).original_form
    key = id_for(deck, "volume")
    monkeypatch.setattr("src.ocr_evidence._read_pages", lambda *_: {})
    reviewed = verify_grouped_evidence("unused.pdf", deck)
    ready = prepare_grouped_scoring(merge_grouped_profile(form, deck, reviewed), load_v5_rubric())
    assert ready.eligible[key].number.source_expression == "$5M"
    assert ready.eligible[key].review_required
    assert reviewed.items[key].findings[0].outcome == "insufficient"

    def unavailable(*_):
        raise ImportError

    monkeypatch.setattr("src.ocr_evidence._read_pages", unavailable)
    reviewed = verify_grouped_evidence("unused.pdf", deck)
    blocked = prepare_grouped_scoring(merge_grouped_profile(form, deck, reviewed), load_v5_rubric())
    assert key in blocked.excluded and key in blocked.numerical_withholding


def test_rationale_recognizes_literal_seed_round_label():
    from src.numerical_coverage import uncovered_rationale

    claim = fixture().extracted.groups.traction.items[0].numerical_claim.model_copy(update={
        "metric": "Series Seed", "reporting_period": "Sept. 2014",
        "source_expression": "$3.1M", "evidence_components": ["Series Seed", "Sept. 2014", "$3.1M"],
    })
    assert not uncovered_rationale("Prior funding includes a Sept. 2014 Series Seed of $3.1M.", (claim,))
    assert uncovered_rationale("Revenue was $3.1M.", (claim,))


def test_independent_qualitative_churn_clause_is_kept():
    from src.numerical_coverage import remove_numeric_clauses

    assert remove_numeric_clauses("Monthly user churn is -3%, and net MRR churn is negative.") == (
        "net MRR churn is negative.", ("Monthly user churn is -3%",),
    )


def test_rationale_can_restate_linked_duration_but_not_a_different_period():
    from src.numerical_coverage import uncovered_rationale

    claim = fixture().extracted.groups.traction.items[0].numerical_claim.model_copy(update={
        "metric": "Spent", "reporting_period": "18 months", "source_expression": "$1.3m",
    })
    assert not uncovered_rationale("The company spent $1.3m over 18 months.", (claim,))
    assert uncovered_rationale("The company spent $1.3m over 12 months.", (claim,))


@pytest.mark.parametrize(("text", "outcome"), [
    ("$1.8M left from the last seed round.", "provisional"),
    ("$8.1M left from the last seed round.", "withheld"),
    ("-$1.8M left from the last seed round.", "withheld"),
    ("$1.8M raised in the last seed round.", "withheld"),
    ("$1.8M left from the last seed round. ARR was $4M.", "withheld"),
])
def test_numerical_wording_fallback_vs_unsupported_scoring_basis(monkeypatch, text, outcome):
    from dataclasses import replace
    from src.grouped_evidence import GroupedDeckExtraction, build_evidence_index

    deck = fixture(numeric=False)
    original = fixture().extracted.groups.traction.items[0].numerical_claim
    cash = original.model_copy(update={
        "metric": "Left from last seed round", "source_expression": "$1.8M",
        "reporting_period": None, "magnitude": "1.8",
        "evidence_components": ["$1.8M", "Left from last seed round"],
    })
    raw = deck.extracted.model_dump()
    raw["groups"]["traction"]["items"] = [{
        "basis": "explicit", "ref": "cash", "slot": "capital_efficiency", "statement": "Cash remains available.",
        "slide_numbers": [2], "numerical_claim": cash,
    }]
    ex = GroupedDeckExtraction.model_validate(raw)
    deck = replace(deck, extracted=ex, evidence_index=build_evidence_index(ex, deck.source_record_id))
    monkeypatch.setattr("src.ocr_evidence._read_pages", lambda *_: {})
    profile = merge_grouped_profile(form_profile([]).original_form, deck, verify_grouped_evidence("unused", deck))

    class RewordingScorer(MockScorer):
        def complete_structured(self, prompt, schema, **kwargs):
            complete = super().complete_structured(prompt, schema, **kwargs)
            result = complete.content.model_dump()
            result["traction"]["rationale"] = text
            return Completion(schema.model_validate(result), complete.metrics)

    if outcome == "withheld":
        with pytest.raises(ValueError, match="uncovered material number") as failure:
            score_grouped_profile(profile, RewordingScorer())
        partial = failure.value.partial_scoring
        assert len(partial.scores) == 4 and "traction" not in partial.scores
        assert partial.decision is None and partial.rationale_reviews == {"traction.rationale": "unsupported_basis"}
    else:
        result = score_grouped_profile(profile, RewordingScorer())
        score = result.scores["traction"]
        assert score.validation_status == "provisional" and score.score == 5
        assert score.rationale == "Selected eligible evidence: " + result.evidence.eligible[id_for(deck, "cash")].statement
        assert text not in score.rationale
        assert result.rationale_reviews == {"traction.rationale": "wording_only"}
