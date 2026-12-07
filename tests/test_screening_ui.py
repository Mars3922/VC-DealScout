import json
from pathlib import Path
from types import SimpleNamespace

import pymupdf
import pytest
from streamlit.testing.v1 import AppTest

import screening_ui

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "results/run-035dc8370832/result.json"


def write_record(path, data):
    path.mkdir()
    (path / "result.json").write_text(json.dumps(data), encoding="utf-8")
    (path / "rubric.json").write_text(
        json.dumps({"criteria": {"sector_fit": {"weight_percent": 25}}}), encoding="utf-8"
    )
    (path / "configuration.json").write_text(
        json.dumps({"source_pdf": "test.pdf"}), encoding="utf-8"
    )


@pytest.mark.skipif(not DEMO.is_file(), reason="The saved Front demo record is local.")
def test_saved_demo_displays_without_calling_pipeline(monkeypatch):
    monkeypatch.setattr(screening_ui, "run_screening", lambda *args, **kwargs: pytest.fail("Demo called pipeline"))
    app = AppTest.from_string("from app import _saved_demo\n_saved_demo()").run()
    assert not app.exception
    assert any("No API calls" in info.value for info in app.info)
    assert [metric.label for metric in app.metric] == ["Reported API cost", "Tokens", "Execution time"]
    assert len(app.expander) == 2
    assert len(app.get("download_button")) == 1
    memo = screening_ui._memo_html(screening_ui.load_record(DEMO))
    assert "Front" in memo and "Provisional pass" in memo and "Human review required" in memo
    assert all(label in memo for label in screening_ui.FACTS.values())
    assert all(label in memo for label in screening_ui.CRITERIA.values())


def test_invalid_upload_never_calls_pipeline(tmp_path, monkeypatch):
    monkeypatch.setattr(screening_ui, "run_screening", lambda *args, **kwargs: pytest.fail("Invalid PDF called pipeline"))
    with pytest.raises(ValueError, match="readable, nonempty PDF"):
        screening_ui.run_upload(b"not a PDF", tmp_path, lambda *args, **kwargs: None)
    assert list(tmp_path.iterdir()) == []


def test_upload_uses_existing_pipeline_and_loads_failed_result(tmp_path, monkeypatch):
    with pymupdf.open() as document:
        document.new_page()
        pdf = document.tobytes()
    progresses = []
    failed = {
        "assessment_completeness": "failed",
        "human_review_required": True, "decision": None,
        "failure": {"stage": "verification", "message": "OpenRouter request timed out."},
        "extraction": {"facts": {"company_description": {
            "value": "Acme provides <script>alert(1)</script>",
            "evidence": {"status": "cited", "slide_numbers": [1]},
        }}},
    }
    report = tmp_path / "record"
    write_record(report, failed)

    def backend(pdf_path, configuration, *, transport):
        assert pdf_path.read_bytes() == pdf
        assert configuration.results_dir == tmp_path
        transport.close()
        return SimpleNamespace(run_dir=report)

    monkeypatch.setattr(screening_ui, "run_screening", backend)
    record = screening_ui.run_upload(pdf, tmp_path, lambda value, **_: progresses.append(value))
    assert progresses == [10, 100]
    assert record.title == "Acme"
    assert record.raw == (report / "result.json").read_bytes()
    memo = screening_ui._memo_html(record)
    assert "No verdict" in memo and "Human review required" in memo
    assert "<script>" not in memo and "&lt;script&gt;" in memo


def test_saved_results_tab_replays_preliminary_memo_offline(monkeypatch):
    import v5_ui

    saved = (ROOT / "results/v6-preliminary-tuning-ce8b86751fe2/frontapp/run-1"
             / "v5-screen-cd0538ad9435/result.json")
    if not saved.is_file():
        pytest.skip("The saved preliminary Front record is local.")

    def unexpected_api(*args, **kwargs):
        pytest.fail("Loading or replaying the saved result called a live workflow.")

    monkeypatch.setattr(v5_ui, "extract_v5_application_deck", unexpected_api)
    monkeypatch.setattr(v5_ui, "run_v5_screening", unexpected_api)
    app = AppTest.from_file(str(ROOT / "app.py")).run()
    saved_tab = app.tabs[1]
    assert saved_tab.label == "Saved Results"
    saved_tab.file_uploader[0].upload("result.json", saved.read_bytes(), "application/json").run()
    assert not app.exception and not app.error
    saved_tab = app.tabs[1]
    assert any("60/100" in item.value and "Pass" in item.value for item in saved_tab.subheader)
    assert saved_tab.header[0].value == "FRONT"
    assert len(saved_tab.get("progress")) == 5
    assert len(saved_tab.warning) == 1
    assert "AI-generated preliminary assessment" in saved_tab.warning[0].value
    assert "Human review required" in saved_tab.warning[0].value
    assert any("regardless of the total score" in item.value for item in saved_tab.caption)
    assert any(item.label == "Missing information" for item in saved_tab.expander)
    assert any("Replay makes no API calls" in item.value for item in saved_tab.caption)
    assert any(item.label == "Review flags" for item in saved_tab.expander)
