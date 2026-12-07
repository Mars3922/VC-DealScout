import json

import httpx

from src.grouped_merge import GroupedApplicationForm
from src.v5_pipeline import extract_v5_application_deck, run_v5_screening
from test_v5_pipeline import api, local_environment, pipeline_output


def empty_form():
    return GroupedApplicationForm(company_name="", items=[], source_record_id="test")


def reply(data):
    return httpx.Response(200, json={"provider": "Wafer", "choices": [{"message": {"content": json.dumps(data)}}],
                                     "usage": {"prompt_tokens": 10, "completion_tokens": 2, "cost": .0002}})


def test_warning_mode_self_contained_scope(local_environment, monkeypatch):
    pdf, config = local_environment
    raw = pipeline_output()
    traction = raw["groups"]["traction"]["items"]
    traction[0]["statement"] = "The company recorded $5M transaction volume."
    traction.extend([
        {"basis": "explicit", "ref": "duplicate-prose", "slot": "transaction_volume",
         "statement": "The company recorded $5M in transaction volume.", "slide_numbers": [2], "numerical_claim": None},
        {"basis": "explicit", "ref": "actual-use", "slot": "active_users",
         "statement": "The deck reports 51 active users.", "slide_numbers": [1], "numerical_claim": None},
    ])
    monkeypatch.setattr("src.ocr_evidence._read_pages", lambda *_: {
        2: {"deck": "test", "slide": 2, "width": 100, "height": 100, "blocks": [{
            "text": "FY 2025 transaction volume $6M", "confidence": .99,
            "box_px": [[0, 0], [90, 0], [90, 10], [0, 10]],
        }]}
    })
    deck = extract_v5_application_deck(pdf, config, transport=httpx.MockTransport(lambda _: reply(raw)), preliminary=True)

    def score(request):
        payload = json.loads(request.content)
        assert payload["provider"]["only"] == ["wafer"]
        packet = json.loads(payload["messages"][0]["content"].split("Scoring packet:\n")[1])
        assert "51 active users" in json.dumps(packet) and "$5M" not in json.dumps(packet)
        scores = {g: {"score": 4, "rationale": "Score based on the evidence.", "evidence_ids": row["evidence_ids"]}
                  for g, row in packet["criterion_inputs"].items()}
        scores["traction"]["rationale"] = "Traction reached $5M."
        scores["traction"]["evidence_ids"] += ["ev-invalid", "ev-invalid"]
        scores["sector_fit"]["score"] = 1
        return reply(scores)

    result = run_v5_screening(empty_form(), deck, config, transport=httpx.MockTransport(score), preliminary=True)
    assert result.assessment_completeness == "provisional" and result.human_review_required
    assert result.decision.verdict == "pass" and len(result.scoring.scores) == 5
    assert result.scoring.scores["traction"].score == 4
    assert result.scoring.scores["market_focus"].score == 0
    assert "$5M" not in result.scoring.scores["traction"].rationale
    assert any("unverified" in flag for flag in result.decision.review_flags)
    assert any("contradictory" in flag for flag in result.decision.review_flags)
    assert any("references were" in flag for flag in result.decision.review_flags)


def test_preliminary_transport_and_empty_extraction_retry(local_environment):
    pdf, config = local_environment
    calls = []

    def extract(request):
        calls.append(request)
        if len(calls) == 1:
            raise httpx.RemoteProtocolError("transient")
        raw = pipeline_output()
        if len(calls) == 2:
            for section in raw["groups"].values():
                section["items"] = []
        return reply(raw)

    deck = extract_v5_application_deck(pdf, config, transport=httpx.MockTransport(extract), preliminary=True)
    assert len(calls) == 3 and deck.extraction.evidence_index
    assert [s.stage for s in deck.stages] == ["extraction_retry", "extraction_retry", "extraction", "ocr"]
    assert len(list(deck.run_dir.glob("extraction-attempt-*/raw-model-response.txt"))) == 2


def test_preliminary_refuses_out_of_range_assessment(local_environment):
    pdf, config = local_environment
    deck = extract_v5_application_deck(pdf, config, transport=api([]))
    result = run_v5_screening(empty_form(), deck, config, transport=api([], sector_score=6), preliminary=True)
    assert result.assessment_completeness == "incomplete" and result.decision is None
