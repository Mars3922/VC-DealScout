from pathlib import Path

import pymupdf
import pytest

from deployment import hosting
from src.pipeline import PipelineConfig


def test_cloud_jobs_isolate_and_clean_credentials_and_files(monkeypatch):
    monkeypatch.setattr(hosting.st, "secrets", {
        "OPENROUTER_API_KEY": "synthetic-key",
        "OPENROUTER_MODEL": PipelineConfig().model_id,
    })
    local = PipelineConfig()
    with hosting.cloud_job(local) as first:
        root = first.env_path.parent
        assert first.env_path.is_file() and "synthetic-key" in first.env_path.read_text()
        assert first.model_id == local.model_id
        first.results_dir.mkdir()
        (first.results_dir / "uploaded.pdf").write_bytes(b"synthetic")
        with pytest.raises(ValueError, match="Another screening"):
            with hosting.cloud_job(local):
                pytest.fail("Concurrent operation acquired the lock")
    assert not root.exists()
    with hosting.cloud_job(local) as second:
        assert second.env_path.parent != root
        replacement = second.env_path.parent
    assert not replacement.exists()


def test_cloud_lock_releases_on_missing_secrets_and_job_failure(monkeypatch):
    monkeypatch.setattr(hosting.st, "secrets", {})
    with pytest.raises(ValueError, match="have not been configured"):
        with hosting.cloud_job(PipelineConfig()):
            pytest.fail("A job without credentials started")
    monkeypatch.setattr(hosting.st, "secrets", {
        "OPENROUTER_API_KEY": "synthetic-key",
        "OPENROUTER_MODEL": PipelineConfig().model_id,
    })
    with pytest.raises(RuntimeError, match="synthetic pipeline failure"):
        with hosting.cloud_job(PipelineConfig()) as job:
            path = job.env_path.parent
            raise RuntimeError("synthetic pipeline failure")
    assert not path.exists()
    with hosting.cloud_job(PipelineConfig()) as job:
        assert job.env_path.is_file()


def test_cloud_checks_slide_limit_before_rendering(tmp_path):
    pdf = tmp_path / "oversized.pdf"
    with pymupdf.open() as deck:
        for _ in range(33):
            deck.new_page()
        deck.save(pdf)
    with pytest.raises(ValueError, match="32-slide"):
        hosting.check_slide_limit(pdf)


def test_cloud_startup_and_replay_need_no_live_secrets(monkeypatch):
    from streamlit.testing.v1 import AppTest
    import v5_ui

    root = Path(__file__).resolve().parents[1]
    saved = (root / "results/v6-preliminary-tuning-ce8b86751fe2/frontapp/run-1"
             / "v5-screen-cd0538ad9435/result.json")
    if not saved.is_file():
        pytest.skip("Historical replay fixture is local.")
    monkeypatch.setattr(hosting, "check_ocr_installation", lambda: None)
    monkeypatch.setattr(hosting.st, "secrets", {})
    monkeypatch.setattr(v5_ui, "extract_v5_application_deck", lambda *a, **k: pytest.fail("Unexpected extraction"))
    monkeypatch.setattr(v5_ui, "run_v5_screening", lambda *a, **k: pytest.fail("Unexpected scoring"))
    app = AppTest.from_file(str(root / "deployment/streamlit_app.py")).run()
    assert not app.exception and not app.error
    assert [tab.label for tab in app.tabs] == ["Screening", "Saved Results"]
    app.tabs[1].file_uploader[0].upload("saved.json", saved.read_bytes(), "application/json").run()
    assert not app.exception and not app.error
    assert any("60/100" in item.value for item in app.tabs[1].subheader)
