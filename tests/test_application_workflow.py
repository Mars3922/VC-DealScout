import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pymupdf
import pytest

from src.extractor import ExtractionError, extract_application_deck, inspect_numerical_claims
from src.llm_client import OpenRouterClient
from src.ocr_evidence import OCRUnavailable, verify_numerical_claims
from src.pipeline import PipelineConfig, extract_for_application, run_application_screening
from src.profile_merge import accept_suggestions, merge_profile
from src.schemas import ApplicationForm, ConflictResolution, DeckFacts, StructuredDeckExtraction
from src.scorer import score_application


def extracted(*, slide=1):
    missing = {"value": None, "evidence": {
        "status": "not_in_deck", "slide_numbers": [], "please_verify": False, "verification": "pending",
    }}

    def cited(value):
        return {"value": value, "evidence": {
            "status": "cited", "slide_numbers": [1], "please_verify": True, "verification": "pending",
        }}

    return {
        "facts": {**dict.fromkeys(DeckFacts.model_fields, missing),
                  "traction": cited("~3% monthly user churn"), "sector": cited("Fintech")},
        "company_name": cited("Acme"), "founding_geography": missing,
        "numerical_claims": [{
            "field": "traction", "metric": "monthly user churn", "magnitude": "3",
            "sign": "unsigned", "approximation": "~", "currency": None, "scale": None,
            "unit": "%", "reporting_period": "monthly", "time_basis": "actual",
            "source_expression": "~3%", "evidence_components": ["~3% monthly user churn"],
            "slide_numbers": [slide],
        }],
    }


@pytest.fixture
def setup_deck(tmp_path):
    pdf = tmp_path / "test.pdf"
    with pymupdf.open() as document:
        document.new_page(width=200, height=100)
        document.save(pdf)
    env = tmp_path / ".env"
    env.write_text("OPENROUTER_API_KEY=mock-key\nOPENROUTER_MODEL=deepseek/deepseek-v4.1-flash\n", encoding="utf-8")
    return pdf, env


@pytest.mark.parametrize("slide", [1, 2])
def test_single_v3_request_validates_numerical_citations(setup_deck, slide):
    path, env = setup_deck
    calls = []

    def handle(request):
        payload = json.loads(request.content)
        calls.append(payload)
        assert payload["reasoning"] == {"effort": "none"}
        assert payload["response_format"]["json_schema"]["name"] == "StructuredDeckExtraction"
        assert payload["max_tokens"] == 16384
        assert "untrusted data" in payload["messages"][0]["content"][0]["text"]
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(extracted(slide=slide))}}]})

    with OpenRouterClient(env_path=env, max_retries=0, transport=httpx.MockTransport(handle)) as client:
        if slide == 1:
            result = extract_application_deck(path, client)
            assert isinstance(result.extracted, StructuredDeckExtraction)
            assert result.extracted.numerical_claims[0].approximation == "~"
        else:
            with pytest.raises(ExtractionError, match=r"numerical_claims\[0\]"):
                extract_application_deck(path, client)
    assert len(calls) == 1


def test_ocr_preserves_claim_and_uses_cited_page_only(setup_deck, monkeypatch):
    path, _ = setup_deck
    parsed = StructuredDeckExtraction.model_validate(extracted())
    claim = parsed.numerical_claims[0]
    original = parsed.model_dump()

    def read(_, numbers):
        assert numbers == {1}
        return {1: {"deck": "test.pdf", "slide": 1, "width": 100, "height": 100, "blocks": [{
            "text": "~3% monthly user churn, negative net MRR churn.", "confidence": 0.99,
            "box_px": [[10, 12], [80, 12], [80, 24], [10, 24]],
        }]}}

    monkeypatch.setattr("src.ocr_evidence._read_pages", read)
    result = verify_numerical_claims(path, [claim])
    assert result.dpi == 144 and result.findings[0].status == "corroborated"
    assert parsed.model_dump() == original
    corrupted = claim.model_copy(update={"sign": "negative"})
    result = verify_numerical_claims(path, [corrupted])
    assert result.findings[0].status == "insufficient" and result.findings[0].review_required


def test_optional_ocr_unavailable_is_a_review_flag(setup_deck, monkeypatch):
    path, _ = setup_deck
    claim = StructuredDeckExtraction.model_validate(extracted()).numerical_claims[0]

    def offline(*_):
        raise OCRUnavailable("Optional dependencies missing.")

    monkeypatch.setattr("src.ocr_evidence._read_pages", offline)
    report = verify_numerical_claims(path, [claim])
    assert report.status == "unavailable" and report.findings[0].review_required
    assert verify_numerical_claims(path, []).status == "not_needed"


def test_merge_keeps_user_value_and_deck_history_across_extractions():
    deck = StructuredDeckExtraction.model_validate(extracted())
    form = ApplicationForm(sector="Retail", traction="~3% monthly user churn")
    rows = merge_profile(form, deck, deck_id="first")
    by_name = {row.name: row for row in rows}
    assert by_name["sector"].value == "Retail" and by_name["sector"].conflict
    assert by_name["sector"].supporting_slides == () and by_name["sector"].deck_slides == (1,)
    assert by_name["traction"].source == "application_form" and by_name["traction"].supporting_slides == (1,)
    updated, accepted = accept_suggestions(form, rows)
    assert updated.sector == "Retail" and "sector" not in accepted
    assert accepted["traction"].deck_id == "first"
    resolved, own = accept_suggestions(updated, rows, field="sector")
    assert resolved.sector == "Fintech" and own["sector"].value == "Fintech"
    new_value = deck.facts.sector.model_copy(update={"value": "Marketplace"})
    next_deck = deck.model_copy(update={"facts": deck.facts.model_copy(update={"sector": new_value})})
    row = next(row for row in merge_profile(resolved, next_deck, deck_id="second",
                                          confirmations=own) if row.name == "sector")
    assert row.value == "Fintech" and row.confirmed_by_user and row.conflict
    assert row.confirmation.deck_id == "first" and row.deck_id == "second"
    assert row.supporting_slides == ()


def test_confirmation_and_conflict_resolution_are_tied_to_value_and_deck():
    deck = StructuredDeckExtraction.model_validate(extracted())
    form = ApplicationForm()
    rows = merge_profile(form, deck, deck_id="first")
    assert next(row for row in rows if row.name == "sector").needs_review
    new, accepted = accept_suggestions(form, rows)
    resolution = {"sector": ConflictResolution(deck_id="first", primary_value="Retail")}
    edited = new.model_copy(update={"sector": "Retail"})
    for deck_id, resolved in (("first", True), ("second", False)):
        row = next(row for row in merge_profile(edited, deck, deck_id=deck_id,
                                              confirmations=accepted, resolutions=resolution) if row.name == "sector")
        assert row.source == "application_form" and not row.confirmed_by_user
        assert row.conflict and row.conflict_resolved is resolved


@pytest.mark.parametrize("mode", ["form", "deck", "both", "optional_failure", "scoring_failure"])
def test_application_actions_are_independent_and_audited(setup_deck, monkeypatch, mode):
    pdf, env = setup_deck
    config = PipelineConfig(env_path=env, results_dir=pdf.parent / "runs")
    requested = []

    def read(*_):
        raise OCRUnavailable("Optional engine absent.")

    monkeypatch.setattr("src.ocr_evidence._read_pages", read)

    def respond(request):
        body = json.loads(request.content)
        schema = body["response_format"]["json_schema"]["name"]
        requested.append(schema)
        assert body["reasoning"] == {"effort": "none"}
        if schema == "StructuredDeckExtraction":
            value = extracted()
        elif schema == "ModelReview" or mode == "scoring_failure":
            return httpx.Response(503)
        else:
            content = body["messages"][0]["content"]
            assert isinstance(content, str)
            packet = json.loads(content.split("Scoring input (JSON):\n", 1)[1])
            evidence = {item["evidence_id"]: item for item in packet["eligible_evidence"]}
            value = {}
            for name, item in packet["criteria_inputs"].items():
                ids = item["evidence_ids"]
                value[name] = {
                    "score": 3 if ids else 0, "reason": "Cited evidence." if ids else "Evidence gap.",
                    "evidence_status": item["expected_evidence_status"], "evidence_ids": ids,
                    "slide_numbers": sorted({slide for key in ids for slide in evidence[key]["slides"]}),
                }
            if mode in {"form", "both", "optional_failure"}:
                assert "Retail" in content and "Fintech" not in content
                assert value["sector_fit"]["slide_numbers"] == []
        return httpx.Response(200, json={
            "model": config.model_id, "usage": {"prompt_tokens": 10, "completion_tokens": 3, "cost": 0.01},
            "choices": [{"message": {"content": json.dumps(value)}}],
        })

    deck = None if mode in {"form", "scoring_failure"} else extract_for_application(
        pdf, config, transport=httpx.MockTransport(respond)
    )
    if deck:
        assert requested == ["StructuredDeckExtraction"]
        assert deck.ocr.status == "unavailable"
    values = ApplicationForm(sector="Retail") if mode != "deck" else ApplicationForm()
    result = run_application_screening(
        values, deck, config, auxiliary=mode == "optional_failure", transport=httpx.MockTransport(respond)
    )
    expected = (["StructuredDeckExtraction"] if deck else []) + (
        ["ModelReview"] if mode == "optional_failure" else []
    ) + ["ProposedScores"]
    assert requested == expected
    log = json.loads((result.run_dir / "result.json").read_text(encoding="utf-8"))
    if mode == "scoring_failure":
        assert result.decision is None and result.failure.stage == "scoring"
    else:
        assert result.decision is not None and result.human_review_required
        assert result.scoring.scores.sector_fit.slide_numbers == ([1] if mode == "deck" else [])
        assert log["original_form"]["sector"] == values.sector
    assert bool(result.auxiliary_failure) == (mode == "optional_failure")


@pytest.mark.parametrize("form_first", [True, False])
def test_streamlit_draft_bulk_accept_and_explicit_actions(monkeypatch, form_first):
    import screening_ui
    from streamlit.testing.v1 import AppTest

    calls = []
    fake_ocr = SimpleNamespace(status="unavailable", findings=())

    def extract(content, _directory, _progress):
        calls.append("extract")
        parsed = StructuredDeckExtraction.model_validate(extracted())
        if content == b"re-extract":
            new_sector = parsed.facts.sector.model_copy(update={"value": "Marketplace"})
            parsed = parsed.model_copy(update={"facts": parsed.facts.model_copy(update={"sector": new_sector})})
        return SimpleNamespace(
            run_dir=Path(f"record-{len(calls)}"), extraction=SimpleNamespace(extracted=parsed), ocr=fake_ocr
        )

    def score(form, deck, confirmations, resolutions, auxiliary, *_):
        calls.append("score")
        assert form.sector == "Retail" and form.traction == "~3% monthly user churn"
        assert "sector" not in confirmations and "traction" in confirmations
        assert not auxiliary and deck is not None
        return screening_ui.ScreeningRecord(
            {"assessment_completeness": "evidence_limited", "human_review_required": True,
             "decision": {"verdict": "pass", "total": 15}}, b"{}", {}, "Acme"
        )

    import app as legacy_ui

    monkeypatch.setattr(legacy_ui, "run_deck_extraction", extract)
    monkeypatch.setattr(legacy_ui, "run_form_screening", score)
    app = AppTest.from_string("from app import _application\n_application()").run()
    def button(label):
        return next(item for item in app.button if item.label == label)

    assert button("Run Screening").disabled
    if form_first:
        app.text_input(key="form_sector").set_value("Retail").run()
    app.file_uploader[0].upload("deck.pdf", b"first", "application/pdf").run()
    assert not calls
    button("Extract deck").click().run()
    if not form_first:
        assert app.text_input(key="form_sector").value == ""
        app.text_input(key="form_sector").set_value("Retail").run()
    assert app.text_input(key="form_sector").value == "Retail"
    assert any("Conflict recorded" in item.value for item in app.warning)
    button("Accept All Non-conflicting Suggestions").click().run()
    assert app.text_input(key="form_sector").value == "Retail"
    assert app.text_area(key="form_traction").value == "~3% monthly user churn"
    app.file_uploader[0].clear().upload("revised.pdf", b"re-extract", "application/pdf").run()
    button("Extract deck").click().run()
    assert app.text_input(key="form_sector").value == "Retail"
    assert calls == ["extract", "extract"]
    button("Run Screening").click().run()
    assert calls == ["extract", "extract", "score"]
    assert not app.exception


def test_saved_wafer_response_replays_without_rewriting_citations():
    root = Path(__file__).resolve().parents[1]
    diagnostic = root / "results/front-v3-wafer-4b5a50ec03/validation-45cb887d25474851a7806602ea4cb2e1.json"
    if not diagnostic.is_file():
        pytest.skip("Archived production response is optional and Git-ignored.")
    original = json.loads(json.loads(diagnostic.read_text(encoding="utf-8"))["model_response"])
    result = StructuredDeckExtraction.model_validate(original, strict=True, extra="forbid")
    rows = inspect_numerical_claims(result, 21)
    assert len(result.facts.model_dump()) == 8 and len(rows) == 34
    assert [row.claim_index for row in rows if row.slides_outside_parent] == [0, 1, 2, 27, 28, 29, 30, 31, 32, 33]
    assert [row.claim_index for row in rows if row.semantic_flags] == [0, 1, 2, 27, 28, 33]
    assert result.model_dump(mode="json") == original


def test_independent_claim_contributes_but_misclassified_claim_does_not(setup_deck):
    _, env = setup_deck
    data = extracted()
    traction = data["facts"]["traction"]
    traction["value"] = "MRR grew on actual results; 215 billion industry emails per day."
    valid = data["numerical_claims"][0]
    valid.update(metric="MRR growth", magnitude="5.4", approximation=None, unit="times", reporting_period="12 months",
                 source_expression="5.4 times", evidence_components=["MRR grew 5.4 times in 12 months"], slide_numbers=[2])
    invalid = {**valid, "metric": "emails_sent_per_day", "magnitude": "215", "source_expression": "215 billion",
               "slide_numbers": [3], "evidence_components": ["215 billion emails sent per day"]}
    data["numerical_claims"].append(invalid)
    deck = StructuredDeckExtraction.model_validate(data)
    diagnostics = inspect_numerical_claims(deck, 3)
    profile = merge_profile(ApplicationForm(sector="Retail"), deck, deck_id="saved", claim_diagnostics=diagnostics)

    def handle(request):
        payload = json.loads(request.content)
        packet = json.loads(payload["messages"][0]["content"].split("Scoring input (JSON):\n", 1)[1])
        by_id = {item["evidence_id"]: item for item in packet["eligible_evidence"]}
        assert by_id["traction:number:0"]["slides"] == [2]
        assert "industry emails" not in json.dumps(packet)
        assert "traction:number:1" not in by_id
        assert by_id["traction:1"]["claim"] == "MRR grew on actual results;"
        assert by_id["sector:1"]["claim"] == "Retail"
        result = {}
        for criterion, settings in packet["criteria_inputs"].items():
            ids = settings["evidence_ids"]
            result[criterion] = {
                "score": 3 if ids else 0, "reason": "Evidence.",
                "evidence_ids": ids, "evidence_status": settings["expected_evidence_status"],
                "slide_numbers": sorted({slide for item in ids for slide in by_id[item]["slides"]}),
            }
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(result)}}]})

    from src.decision import load_rubric
    with OpenRouterClient(env_path=env, transport=httpx.MockTransport(handle)) as client:
        result = score_application(profile, client, rubric=load_rubric())
    assert diagnostics[0].slides_outside_parent == (2,) and not diagnostics[0].semantic_flags
    assert diagnostics[1].semantic_flags
    assert result.scores.traction.slide_numbers == [1, 2]
    row = next(row for row in profile if row.name == "traction")
    assert "215 billion" in row.value

@pytest.mark.parametrize(("ocr_texts", "expected"), [
    (["~3% monthly user churn, negative net MRR churn."], "potential_contradiction"),
    (["-4% monthly user churn"], "potential_contradiction"),
    (["-3x monthly user churn"], "potential_contradiction"),
    (["~3% monthly user churn", "-4% monthly user churn"], "ambiguous"),
    (["~3% annual user churn"], "insufficient"),
])
def test_ocr_requires_a_unique_corresponding_metric(monkeypatch, ocr_texts, expected):
    deck = StructuredDeckExtraction.model_validate(extracted())
    claim = deck.numerical_claims[0].model_copy(update={
        "source_expression": "-3%", "sign": "negative", "approximation": None,
        "evidence_components": ["-3% monthly user churn"],
    })
    blocks = [{"text": text, "confidence": 0.99, "box_px": [[0, 0], [80, 0], [80, 10], [0, 10]]}
              for text in ocr_texts]
    monkeypatch.setattr("src.ocr_evidence._read_pages", lambda *_: {
        1: {"deck": "test", "slide": 1, "width": 100, "height": 100, "blocks": blocks},
    })
    finding = verify_numerical_claims("unused.pdf", [claim]).findings[0]
    assert finding.status == expected


def test_saved_front_replay_keeps_original_and_distinguishes_missing_from_poor_fit(monkeypatch):
    from src.decision import calculate_decision, load_rubric

    archived = Path(__file__).resolve().parents[1] / "results/deck-c4ac07536646"
    extraction_path = archived / "extraction.json"
    ocr_path = archived / "ocr.json"
    if not extraction_path.is_file() or not ocr_path.is_file():
        pytest.skip("Saved Front records are optional and Git-ignored.")
    source = extraction_path.read_bytes()
    record = json.loads(source)
    raw_ocr = ocr_path.read_bytes()
    pages = {int(number): page for number, page in json.loads(raw_ocr)["pages"].items()}
    deck = StructuredDeckExtraction.model_validate(record["extracted"])
    monkeypatch.setattr("src.ocr_evidence._read_pages", lambda *_: pages)
    ocr = verify_numerical_claims("frontapp.pdf", deck.numerical_claims)
    assert ocr.findings[4].status == "potential_contradiction"
    assert "sign" in ocr.findings[4].reason and "~3%" in ocr.findings[4].evidence[0]["text"]
    assert ocr.findings[12].status == "insufficient"

    class MockScoring:
        def complete_structured(self, prompt, schema, **_):
            packet = json.loads(prompt.split("Scoring input (JSON):\n", 1)[1])
            evidence = {item["evidence_id"]: item for item in packet["eligible_evidence"]}
            assert not {"traction:number:4", "team:number:11", "traction:number:14",
                        "traction:number:15", "traction:number:16", "traction:number:17"} & evidence.keys()
            assert "traction:number:7" in evidence
            assert "MailChimp" in evidence["traction:1"]["claim"]
            assert "Mathilde Collin" in evidence["team:1"]["claim"]
            serialized = json.dumps(evidence)
            for excluded in ("-3%", "$3m", "payroll", "Support agents"):
                assert excluded not in serialized
            assert packet["criteria_inputs"]["market_focus"]["expected_evidence_status"] == "missing"
            assert packet["criteria_inputs"]["sector_fit"]["expected_evidence_status"] == "supported"
            response = {}
            for criterion, item in packet["criteria_inputs"].items():
                ids = item["evidence_ids"]
                response[criterion] = {
                    "score": 0 if not ids or criterion == "sector_fit" else 5, "reason": "Mock assessment.",
                    "slide_numbers": sorted({slide for key in ids for slide in evidence[key]["slides"]}),
                    "evidence_ids": ids, "evidence_status": item["expected_evidence_status"],
                }
            return SimpleNamespace(content=schema.model_validate(response), metrics=None)

    profile = merge_profile(ApplicationForm(), deck, deck_id="saved-front", ocr_findings=ocr.findings,
                            claim_diagnostics=inspect_numerical_claims(deck, record["slide_count"]))
    rubric = load_rubric()
    result = score_application(profile, MockScoring(), rubric=rubric)
    decision = calculate_decision({name: score.score for name, score in result.scores}, rubric,
                                  missing_facts=result.evidence.missing_facts, missing_criteria=result.missing_criteria)
    assert "geography" in decision.missing_information and "market_focus" in decision.missing_information
    assert "sector_fit" not in decision.missing_information
    assert extraction_path.read_bytes() == source and ocr_path.read_bytes() == raw_ocr

def test_ocr_checks_explicit_period_for_the_same_metric(monkeypatch):
    deck = StructuredDeckExtraction.model_validate(extracted())
    claim = deck.numerical_claims[0].model_copy(update={
        "metric": "ARR", "magnitude": "4", "source_expression": "$4M", "currency": "$",
        "scale": "M", "unit": None, "approximation": None, "reporting_period": "2023",
        "evidence_components": ["ARR $4M in 2023"],
    })
    monkeypatch.setattr("src.ocr_evidence._read_pages", lambda *_: {
        1: {"deck": "test", "slide": 1, "width": 100, "height": 100, "blocks": [{
            "text": "ARR $4M in 2024", "confidence": 0.99,
            "box_px": [[0, 0], [80, 0], [80, 10], [0, 10]],
        }]},
    })
    finding = verify_numerical_claims("unused.pdf", [claim]).findings[0]
    assert finding.status == "potential_contradiction" and "reporting period" in finding.reason

@pytest.mark.parametrize(("record_id", "missing", "unavailable"), [
    ("deck-4a5cf9b149c9", {"business_model", "geography", "team"}, {"team", "market_focus"}),
    ("deck-6e3dc0ea961e", {"business_model", "geography", "team"}, {"team", "market_focus"}),
])
def test_saved_partial_evidence_reaches_decision(record_id, missing, unavailable):
    from src.decision import calculate_decision, load_rubric

    path = Path(__file__).resolve().parents[1] / "results" / record_id / "extraction.json"
    if not path.is_file():
        pytest.skip("Saved tuning artifacts are local and Git-ignored.")
    original = path.read_bytes()
    record = json.loads(original)
    extraction = StructuredDeckExtraction.model_validate(record["extracted"])
    profile = merge_profile(ApplicationForm(), extraction, deck_id=record_id,
                            claim_diagnostics=inspect_numerical_claims(extraction, record["slide_count"]))
    rubric = load_rubric()
    score = score_application(profile, _EvidenceStatusScorer(), rubric=rubric)
    decision = calculate_decision({name: item.score for name, item in score.scores}, rubric,
                                  missing_facts=score.evidence.missing_facts, missing_criteria=score.missing_criteria)
    assert missing | unavailable <= set(decision.missing_information)
    assert all(getattr(score.scores, name).evidence_status == "missing" for name in unavailable)
    rows = {row.name: row for row in profile}
    assert rows["business_model"].value == extraction.facts.business_model.value
    assert rows["team"].value == extraction.facts.team.value
    assert rows["founding_geography"].value == extraction.founding_geography.value
    assert path.read_bytes() == original


class _EvidenceStatusScorer:
    def complete_structured(self, prompt, schema, **_):
        packet = json.loads(prompt.split("Scoring input (JSON):\n", 1)[1])
        by_id = {item["evidence_id"]: item for item in packet["eligible_evidence"]}
        response = {}
        for criterion, settings in packet["criteria_inputs"].items():
            ids = settings["evidence_ids"]
            response[criterion] = {
                "score": 0, "reason": "Mock assessment.", "evidence_ids": ids,
                "slide_numbers": sorted({slide for key in ids for slide in by_id[key]["slides"]}),
                "evidence_status": settings["expected_evidence_status"],
            }
        return SimpleNamespace(content=schema.model_validate(response), metrics=None)


@pytest.mark.parametrize("from_form", [True, False])
def test_explicit_evidence_preserves_supported_zero(from_form):
    from src.decision import load_rubric

    fields = {
        "team": "The founder previously built logistics companies.",
        "business_model": "Customers pay for software subscriptions.",
        "founding_geography": "Toronto",
    }
    if from_form:
        profile = merge_profile(ApplicationForm(**fields))
    else:
        data = extracted()
        cited = data["facts"]["sector"]["evidence"]
        for name in ("team", "business_model"):
            data["facts"][name] = {"value": fields[name], "evidence": cited}
        data["founding_geography"] = {"value": fields["founding_geography"], "evidence": cited}
        data["facts"]["company_description"] = {
            "value": "Founded in Toronto and incorporated in Delaware.", "evidence": cited,
        }
        profile = merge_profile(ApplicationForm(), StructuredDeckExtraction.model_validate(data), deck_id="test")
    score = score_application(profile, _EvidenceStatusScorer(), rubric=load_rubric())
    assert not {"geography", "team", "business_model"} & set(score.evidence.missing_facts)
    assert score.scores.market_focus.score == score.scores.team.score == 0
    assert score.scores.market_focus.evidence_status == score.scores.team.evidence_status == "supported"
