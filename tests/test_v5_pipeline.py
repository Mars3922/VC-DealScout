import json

import httpx
import pymupdf
import pytest

from evaluation.metrics import grade, summarize
from evaluation.run import checked_decks, configuration
from src.grouped_merge import EvidenceAction, GroupedApplicationForm, GroupedFormItem, merge_grouped_profile
from src.pipeline import PipelineConfig
from src.v5_pipeline import extract_v5_application_deck, load_v5_record, run_v5_screening
from test_grouped_extraction import as_wire, grouped_output


@pytest.fixture
def local_environment(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("OPENROUTER_API_KEY=mock-key\nOPENROUTER_MODEL=deepseek/deepseek-v4.1-flash\n")
    pdf = tmp_path / "synthetic.pdf"
    with pymupdf.open() as doc:
        doc.new_page()
        doc.new_page()
        doc.save(pdf)
    def mock_ocr(_, numbers):
        return {n: {"deck": "synthetic", "slide": n, "width": 100, "height": 100,
                    "blocks": [{"text": "FY 2025 transaction volume $5M", "confidence": .99,
                                "box_px": [[0, 0], [80, 0], [80, 10], [0, 10]]}]} for n in numbers}
    monkeypatch.setattr("src.ocr_evidence._read_pages", mock_ocr)
    return pdf, PipelineConfig(env_path=env, results_dir=tmp_path / "results")


def pipeline_output():
    result = grouped_output()
    claim = result["groups"]["traction"]["items"][0]["numerical_claim"]
    claim["evidence_components"] = ["FY 2025 transaction volume $5M"]
    return as_wire(result)


def api(calls, *, sector_score=None, full=False):
    def handle(request):
        data = json.loads(request.content)
        assert data["model"] == "deepseek/deepseek-v4.1-flash"
        assert data["reasoning"] == {"effort": "none"}
        assert data["provider"]["allow_fallbacks"] is False
        schema = data["response_format"]["json_schema"]["name"]
        calls.append(schema)
        if schema == "GroupedDeckExtractionDraft":
            result = pipeline_output()
            if full:
                for group, slot in (("stage_and_round", "current_round"), ("team", "experience"),
                                    ("market_focus", "target_market")):
                    result["groups"][group] = {"gaps": [], "items": [{
                        "basis": "explicit", "ref": "ref-" + group, "slot": slot, "statement": "Evidence on deck",
                        "slide_numbers": [1], "numerical_claim": None,
                    }]}
                result["groups"]["team"]["items"].append({
                    "basis": "explicit", "ref": "ref-track", "slot": "track_record",
                    "statement": "The CTO shipped billing products and the CEO grew sales.",
                    "slide_numbers": [1], "numerical_claim": None,
                })
        elif schema == "GroupedScoreResponse":
            packet = json.loads(data["messages"][0]["content"].split("\nScoring packet:\n")[1])
            result = {}
            for key, item in packet["criterion_inputs"].items():
                score = item["exact"] if item["exact"] is not None else item["maximum"]
                if key == "sector_fit" and sector_score is not None:
                    score = sector_score
                result[key] = {"score": score, "rationale": "Local fixture.",
                               "evidence_ids": item["evidence_ids"]}
        else:
            pytest.fail("Default workflow made an unexpected advisory call")
        return httpx.Response(200, json={"provider": "Mock", "choices": [{"message": {
            "content": json.dumps(result)}}], "usage": {"prompt_tokens": 20, "completion_tokens": 10,
                                                         "cost": .0002}})
    return httpx.MockTransport(handle)


def make_form(entries=()):
    return GroupedApplicationForm(company_name="Example", source_record_id="test-form",
                                  items=[GroupedFormItem(group=g, slot=s, value=v) for g, s, v in entries])


@pytest.mark.parametrize("workflow", ["deck-only", "form-only", "form-first", "deck-first"])
def test_workflows_and_saved_replay(local_environment, workflow):
    pdf, config = local_environment
    calls = []
    form_items = [("sector_fit", "primary_customers", "Hospitals only.")]
    deck = None
    form = make_form(form_items if workflow in {"form-first", "form-only"} else [])
    if workflow != "form-only":
        deck = extract_v5_application_deck(pdf, config, transport=api(calls))
    if workflow == "deck-first":
        form = make_form(form_items)
    state = merge_grouped_profile(form, deck.extraction if deck else None, deck.verification if deck else None)
    actions = ()
    if workflow in {"form-first", "deck-first"}:
        slot = next(slot for slot in state.slots if slot.slot == "primary_customers")
        assert slot.deck[0].conflict and slot.form_selected
        actions = (EvidenceAction("keep_form", slot.deck[0].identity.evidence_id, slot.form.evidence_id),)
    result = run_v5_screening(form, deck, config, actions=actions, transport=api(calls))
    assert calls == (["GroupedDeckExtractionDraft"] if deck else []) + ["GroupedScoreResponse"]
    record = load_v5_record((result.run_dir / "result.json").read_bytes())
    assert record["decision"]["verdict"] == "pass"
    assert result.total_api_cost == pytest.approx(.0004 if deck else .0002)
    assert result.elapsed_seconds >= 0
    if deck:
        extracted = json.loads((deck.run_dir / "result.json").read_bytes())
        assert json.loads((deck.run_dir / "raw-model-response.txt").read_text(encoding="utf8")) == pipeline_output()
        assert not extracted["extraction"]["quarantined"]
        assert extracted["extraction"]["extracted"]["groups"]["traction"]["items"][0]["ref"] == "volume"
        assert result.scoring.scores["traction"].score == 5
        segment_id = deck.extraction.evidence_index["segment"].evidence_id
        assert (segment_id in result.scoring.evidence.eligible) == (workflow == "deck-only")
        reviewed = {"facts": {"sector": "correct"},
                    "evidence_items": {deck.extraction.evidence_index["volume"].evidence_id: "supported"},
                    "inferences": {segment_id: {"premises": "supported", "reasoning": "unsupported"}}}
        human = {"facts": {"sector": {"status": "present", "slides": [1]},
                           "team": {"status": "missing", "slides": []}},
                 "criteria": {"traction": {"score": 5}}, "verdict": "pass"}
        measured = grade({"status": "completed"}, extracted, record, human, reviewed)
        assert measured["fact_accuracy"]["correct"] == 2
        assert len(measured["projected_facts"]) == 8
        assert measured["evidence_accuracy"]["correct"] == 1
        assert measured["inference_quality"]["correct"] == 0
        assert measured["unsupported_claims"]["human_labels"]["unsupported"] == 1
        assert summarize([measured] * 3)["inference_quality"]["graded"] == 3
    else:
        assert result.scoring.scores["sector_fit"].sources


def test_boundary_and_sector_override_through_integrated_path(local_environment):
    pdf, config = local_environment
    calls = []
    deck = extract_v5_application_deck(pdf, config, transport=api(calls, full=True))
    result = run_v5_screening(make_form(), deck, config, transport=api(calls, sector_score=1))
    assert result.decision.total == 80 and result.decision.threshold_verdict == "advance"
    assert result.decision.verdict == "pass" and result.decision.override_reasons
    assert calls == ["GroupedDeckExtractionDraft", "GroupedScoreResponse"]


def test_v5_batch_gate_and_configuration():
    assert configuration()["prompt"] == "V3"
    v5 = configuration("v5")
    assert v5["provider"] == "wafer" and v5["reasoning"] == "none"
    assert "config/investment_criteria_v5.toml" in v5["sha256"]
    with pytest.raises(ValueError, match="freeze"):
        checked_decks("held_out", ["sentinel.pdf"], None, "v5")


@pytest.mark.parametrize("bad_response", [False, True])
def test_streamlit_preliminary_form_screen(local_environment, monkeypatch, bad_response):
    from pathlib import Path

    from streamlit.testing.v1 import AppTest
    import v5_ui

    _, config = local_environment
    calls = []

    def screen(form, deck, _ui_config, **kwargs):
        assert kwargs["preliminary"] is True
        return run_v5_screening(form, deck, config, transport=api(calls, sector_score=6 if bad_response else None),
                                **kwargs)

    monkeypatch.setattr(v5_ui, "run_v5_screening", screen)
    app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py")).run()
    assert [tab.label for tab in app.tabs] == ["Screening", "Saved Results"]
    assert not app.radio
    assert app.title[0].value == "VC DealScout"
    assert app.caption[0].value == "AI-powered venture capital screening"
    assert any(item.value == "Maximum 32 slides per deck." for item in app.caption)
    assert any("Drafted with assistance from Codex (OpenAI)" in item.value for item in app.caption)
    assert all("preliminary screening" not in item.label for item in app.checkbox)
    assert {group for group in ("Sector fit", "Stage and round", "Traction", "Team", "Market focus")} <= {
        expander.label for expander in app.expander
    }
    app.text_area(key="v5_form_sector_fit_sector").set_value("An enterprise fintech product").run()
    next(button for button in app.button if button.label == "Run screening").click().run()
    assert not app.exception and calls == ["GroupedScoreResponse"]
    if bad_response:
        assert any("Incomplete screening" in warning.value for warning in app.warning)
        assert any(item.value == "No recommendation" for item in app.subheader)
        assert any(expander.label == "Preserved evidence and verification" for expander in app.expander)
        return
    assert any("25/100" in heading.value for heading in app.subheader)
    assert len(app.warning) == 1
    assert "AI-generated preliminary assessment" in app.warning[0].value
    assert "Human review required" in app.warning[0].value
    assert any("Self-reported form" in item.value for item in app.text)
    assert any("OCR corroboration" in caption.value for caption in app.caption)


@pytest.mark.parametrize("bad_response", [False, True])
def test_evaluation_runner_uses_v5_with_mock_transport(local_environment, monkeypatch, tmp_path, bad_response):
    from dataclasses import replace
    from pathlib import Path
    from evaluation import run as runner

    pdf, config = local_environment
    requests = []
    monkeypatch.setattr(runner.pipeline, "PipelineConfig", lambda **kwargs: replace(config, **kwargs))
    monkeypatch.setattr(runner, "Wafer", lambda stage, calls: api(requests, sector_score=6 if bad_response else None))
    out = tmp_path / "trial"
    assert runner.run(pdf, out, "v5") is not bad_response
    manifest = json.loads((out / "trial.json").read_bytes())
    assert manifest["configuration"]["workflow"] == "v5"
    assert manifest["status"] == ("incomplete" if bad_response else "provisional")
    if bad_response:
        assert manifest["failure"]["issues"][0]["path"] == ["sector_fit", "score"]
        assert load_v5_record(Path(manifest["screening"]).read_bytes())["decision"] is None
    assert requests == ["GroupedDeckExtractionDraft", "GroupedScoreResponse"]


def test_individual_confirmation_is_serialized_without_overwriting_form(local_environment):
    pdf, config = local_environment
    calls = []
    deck = extract_v5_application_deck(pdf, config, transport=api(calls))
    form = make_form([("sector_fit", "primary_customers", "Hospitals only.")])
    merged = merge_grouped_profile(form, deck.extraction, deck.verification)
    slot = next(slot for slot in merged.slots if slot.slot == "primary_customers")
    selected = slot.deck[0].identity.evidence_id
    result = run_v5_screening(form, deck, config, transport=api(calls), actions=(
        EvidenceAction("use_deck", selected, slot.form.evidence_id),
    ))
    record = load_v5_record((result.run_dir / "result.json").read_bytes())
    row = next(slot for slot in record["profile"]["slots"] if slot["slot"] == "primary_customers")
    assert row["form"]["value"] == "Hospitals only." and not row["form_selected"]
    assert row["deck"][0]["action"]["action"] == "use_deck"
    assert record["scoring"]["scores"]["sector_fit"]["sources"][selected]["human_confirmed"]

@pytest.mark.parametrize("defect", ["interpretation", "invalid_json", "truncated", "timeout"])
def test_scoring_failure_preserves_verified_evidence_and_audit(local_environment, defect):
    pdf, config = local_environment
    calls = []
    deck = extract_v5_application_deck(pdf, config, transport=api(calls))

    def fail(request):
        assert json.loads(request.content)["max_tokens"] == 4096
        calls.append("scoring attempt")
        if defect == "timeout":
            raise httpx.ReadTimeout("mock-key", request=request)
        response = api([]).handle_request(request).json()
        choice = response["choices"][0]
        choice.update(finish_reason="stop", native_finish_reason="stop")
        output = json.loads(choice["message"]["content"])
        output["sector_fit"]["rubric_interpretation"] = {
            "statement": "mock-key", "evidence_ids": ["unselected"],
        }
        raw = json.dumps(output)
        if defect != "interpretation":
            raw = raw[:raw.index("unselected")]
        if defect == "truncated":
            choice.update(finish_reason="length", native_finish_reason="MAX_TOKENS")
        choice["message"]["content"] = raw
        return httpx.Response(200, json=response)

    result = run_v5_screening(make_form(), deck, config, transport=httpx.MockTransport(fail))
    assert calls == ["GroupedDeckExtractionDraft", "scoring attempt"]
    assert result.assessment_completeness == "incomplete"
    assert result.human_review_required and result.decision is None
    if defect == "interpretation":
        assert result.scoring.decision is None
        assert "sector_fit" not in result.scoring.scores and len(result.scoring.scores) == 4
    else:
        assert result.scoring is None
    assert result.verification is deck.verification and any(slot.deck for slot in result.profile.slots)
    assert result.stages[-1].status == "failed"
    assert result.stages[-1].api_attempted
    record = load_v5_record((result.run_dir / "result.json").read_bytes())
    audit = json.loads((result.run_dir / "scoring-response.json").read_bytes())
    context = json.loads((result.run_dir / "scoring-context.json").read_bytes())
    assert context["criterion_inputs"]["sector_fit"]["evidence_ids"]
    assert audit["metrics"]["duration_seconds"] >= 0
    assert record["failure"]["metrics"]["output_token_limit"] == 4096
    assert "mock-key" not in json.dumps([audit, record["failure"]])
    if defect == "timeout":
        assert audit["model_response"] is None and result.total_api_cost is None
    else:
        assert "[REDACTED]" in audit["model_response"]
        assert audit["metrics"]["input_tokens"] == 20
        assert result.total_api_cost == pytest.approx(.0004)
    if defect == "interpretation":
        assert record["failure"]["fields"] == ["sector_fit.rubric_interpretation.evidence_ids"]
    elif defect in {"invalid_json", "truncated"}:
        assert any(issue["code"] == "json_invalid" for issue in record["failure"]["issues"])
    if defect == "truncated":
        assert audit["metrics"]["native_finish_reason"] == "MAX_TOKENS"


def test_grouped_review_keeps_manual_entry_and_confirmations(local_environment, monkeypatch):
    from pathlib import Path

    from streamlit.testing.v1 import AppTest
    import v5_ui

    pdf, config = local_environment
    deck = extract_v5_application_deck(pdf, config, transport=api([]))
    monkeypatch.setattr(v5_ui, "_stage_pdf", lambda *_: pdf)

    def extract(path, _config, *, advisory, progress):
        assert path == pdf and not advisory
        return deck

    monkeypatch.setattr(v5_ui, "extract_v5_application_deck", extract)
    app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py")).run()
    app.file_uploader(key="v5_pdf").upload("synthetic.pdf", b"test", "application/pdf").run()
    app.button(key="v5_extract").click().run()
    assert not app.exception
    assert any("Confirmation is optional" in item.value for item in app.caption)
    criteria = [item for item in app.expander if "deck items" in item.label]
    assert any(item.label.startswith("Sector fit") for item in criteria)
    traction = next(item for item in criteria if item.label.startswith("Traction"))
    assert any("Slides" in item.value and "OCR" in item.value for item in traction.caption)
    assert any(item.label == "Confirm evidence" for item in traction.button)
    next(item for item in traction.button if item.label == "Confirm evidence").click().run()
    assert any("Human-confirmed" in item.value for item in app.caption)
    app.button(key="v5_bulk").click().run()
    assert not app.exception
    app.text_area(key="v5_form_sector_fit_sector").set_value("Self-reported fintech product").run()
    assert not app.exception
    assert app.text_area(key="v5_form_sector_fit_sector").value == "Self-reported fintech product"
    assert next(item for item in app.button if item.label == "Run screening").disabled is False
