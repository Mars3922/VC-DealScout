import json

import httpx
import pytest

from src.decision import calculate_decision, load_rubric
from src.llm_client import OpenRouterClient, OpenRouterError
from src.schemas import DeckFacts, Evidence, ExtractedFact
from src.scorer import prepare_scoring_evidence, score_investment


def fact(value, slides=()):
    return ExtractedFact(value=value, evidence=Evidence(
        status="cited" if value else "not_in_deck", slide_numbers=list(slides),
        please_verify=False, verification="pending",
    ))


def make_facts(**overrides):
    return DeckFacts(**{**{field: fact(None) for field in DeckFacts.model_fields}, **overrides})


def test_partial_evidence_is_salvaged_without_carrying_the_disputed_claim():
    facts = make_facts(traction=fact("ARR reached $1M; monthly churn was -3%.", [8, 9]))
    review = {
        "field": "traction", "status": "contradictory_evidence", "valid_citations": [8, 9],
        "model_finding": {
            "supporting_slides": [8, 9], "unsupported_claims": ["monthly churn was -3%"],
            "source_evidence": [
                {"slide_number": 8, "quote": "ARR reached $1M"},
                {"slide_number": 9, "quote": "monthly churn was -3%"},
            ],
        },
    }
    prepared = prepare_scoring_evidence(facts, [review])
    assert [(e.claim, e.slides, e.please_verify) for e in prepared.eligible] == [
        ("ARR reached $1M", (8,), True),
    ]
    assert "monthly churn was -3%" in facts.traction.value
    assert "traction" not in prepared.missing_facts


def test_unlinked_or_inconsistent_review_cannot_supply_evidence():
    facts = make_facts(business_model=fact("Sells licences.", [11]))
    review = {
        "field": "business_model", "status": "unsupported", "valid_citations": [11],
        "model_finding": {"assessment": "unsupported", "supporting_slides": [11],
                          "supporting_evidence": "Slide 11 says 'Sells licences.'"},
    }
    prepared = prepare_scoring_evidence(facts, [review])
    assert not prepared.eligible
    assert "business_model" not in prepared.missing_facts


@pytest.mark.parametrize(
    ("scores", "total", "verdict"),
    [
        ((4, 4, 4, 4, 4), 80, "advance"),
        ((4, 4, 4, 4, 3), 77, "ask_for_more"),
        ((3, 3, 3, 3, 3), 60, "ask_for_more"),
        ((3, 3, 3, 3, 2), 57, "pass"),
        ((5, 3, 3, 4, 5), 81, "advance"),
        ((5, 5, 5, 5, 0), 85, "advance"),
    ],
)
def test_weighted_scores_and_thresholds(scores, total, verdict):
    rubric = load_rubric()
    result = calculate_decision(dict(zip(rubric["criteria"], scores)), rubric)
    assert (result.total, result.verdict) == (total, verdict)


def test_sector_override_precedes_other_rules_and_preserves_total():
    rubric = load_rubric()
    scores = dict(zip(rubric["criteria"], (1, 5, 5, 5, 5)))
    result = calculate_decision(scores, rubric, missing_facts=("use_of_funds",), review_flags=("manual",))
    assert (result.total, result.threshold_verdict, result.verdict) == (80, "advance", "pass")
    assert len(result.override_reasons) == 1 and "Sector fit" in result.override_reasons[0]
    assert result.missing_information == ("use_of_funds",)
    assert result.review_flags == ("manual",)


def test_missing_evidence_caps_only_advance():
    rubric = load_rubric()
    result = calculate_decision(dict(zip(rubric["criteria"], (5, 5, 5, 5, 0))), rubric,
                                missing_criteria=("market_focus",))
    assert (result.total, result.verdict) == (85, "ask_for_more")
    assert "market_focus" in result.override_reasons[0]
    result = calculate_decision(dict(zip(rubric["criteria"], (3, 3, 3, 3, 2))), rubric,
                                missing_facts=("team",))
    assert result.verdict == "pass" and not result.override_reasons


@pytest.mark.parametrize(
    ("mutation", "error"),
    [
        (None, None),
        ({"stage_and_round": {"score": 5}}, "Series B"),
        ({"stage_and_round": {"slide_numbers": [99]}}, "citations"),
        ({"stage_and_round": {"evidence_ids": ["other"]}}, "unavailable evidence"),
        ({"team": {"score": 1}}, "score zero"),
        ({"traction": {"score": 5.5}}, "does not match"),
    ],
)
def test_scoring_contract(tmp_path, mutation, error):
    facts = make_facts(round=fact("Current round: Series B.", [2]),
                       traction=fact("Forecasts only.", [3]),
                       team=fact("An unverified team claim.", [4]))
    reviews = [
        {"field": name, "status": "model_supported", "valid_citations": [slide],
         "please_verify": name == "round",
         "model_finding": {"assessment": "supported", "supporting_slides": [slide]}}
        for name, slide in (("round", 2), ("traction", 3))
    ]
    env = tmp_path / "mock.env"
    env.write_text("OPENROUTER_API_KEY=mock-key\nOPENROUTER_MODEL=deepseek/deepseek-v4.1-flash\n", encoding="utf-8")

    def handle(request):
        body = json.loads(request.content)
        assert body["reasoning"] == {"effort": "low"}
        assert isinstance(body["messages"][0]["content"], str)
        assert "An unverified team claim" not in body["messages"][0]["content"]
        output = {
            name: {"score": 0, "reason": "Evidence gap.", "slide_numbers": [],
                   "evidence_ids": [], "evidence_status": "missing"}
            for name in load_rubric()["criteria"]
        }
        output["team"]["evidence_status"] = "unresolved"
        output["stage_and_round"] = {
            "score": 4, "reason": "Current Series B.", "slide_numbers": [2],
            "evidence_ids": ["round:1"], "evidence_status": "supported",
        }
        output["traction"] = {
            "score": 0, "reason": "Forecasts only.", "slide_numbers": [3],
            "evidence_ids": ["traction:1"], "evidence_status": "supported",
        }
        for name, changes in (mutation or {}).items():
            output[name].update(changes)
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(output)}}]})

    with OpenRouterClient(env_path=env, transport=httpx.MockTransport(handle)) as client:
        if error:
            with pytest.raises((ValueError, OpenRouterError), match=error):
                score_investment(facts, reviews, client)
        else:
            result = score_investment(facts, reviews, client)
            assert "traction" not in result.missing_criteria
            assert "team" in result.unresolved_criteria
            assert result.scores.traction.evidence_status == "supported"
            assert any("provisional" in note for note in result.review_flags)
