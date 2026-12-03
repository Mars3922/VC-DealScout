import json
from pathlib import Path

import httpx
import pymupdf
import pytest

from src.pipeline import PipelineConfig, run_screening
from src.schemas import DeckFacts


@pytest.mark.parametrize("scenario", [
    "success", "extraction", "verification", "scoring", "unresolved", "manual_review",
])
def test_saved_pipeline_stages_and_failure_paths(tmp_path, scenario):
    path = tmp_path / "deck.pdf"
    with pymupdf.open() as document:
        document.new_page(width=200, height=100)
        document.save(path)
    env = tmp_path / ".env"
    env.write_text("OPENROUTER_API_KEY=mock-key\nOPENROUTER_MODEL=deepseek/deepseek-v4.1-flash\n", encoding="utf-8")
    config = PipelineConfig(env_path=env, results_dir=tmp_path / "runs")
    api_stages = []
    expected_fields = {
        "sector_fit": "sector", "stage_and_round": "round", "traction": "traction",
        "team": "team", "market_focus": "market_and_geography",
    }
    chip = "ARR reached $1M" if scenario == "manual_review" else "Established company"
    values = {field: chip if field == "traction" else "Established company" for field in DeckFacts.model_fields}

    def handle(request):
        payload = json.loads(request.content)
        schema = payload["response_format"]["json_schema"]["name"]
        stage = {"DeckFacts": "extraction", "ModelReview": "verification", "ProposedScores": "scoring"}[schema]
        api_stages.append(stage)
        assert payload["reasoning"] == {"effort": "none"}
        assert payload["provider"] == {"require_parameters": True, "allow_fallbacks": False}
        assert payload["max_tokens"] == (4096 if stage == "scoring" else 16384)
        content = payload["messages"][0]["content"]
        if stage == "extraction":
            prompt = Path("prompts/extraction_v2.txt").read_text(encoding="utf-8")
            assert content[0]["text"] == prompt
        elif stage == "verification":
            assert content[0]["text"].startswith(Path("prompts/verification.txt").read_text(encoding="utf-8"))
        else:
            assert isinstance(content, str)
        if scenario == stage:
            return httpx.Response(503, json={"error": {"message": "mock-key"}})
        if stage == "extraction":
            answer = {name: {"value": value, "evidence": {
                "status": "cited", "slide_numbers": [1], "please_verify": False, "verification": "pending",
            }} for name, value in values.items()}
        elif stage == "verification":
            answer = {"findings": []}
            for name, value in values.items():
                inconsistent = scenario == "unresolved" and name == "sector"
                pairs = []
                if name == "traction" and scenario == "manual_review":
                    expression = {"metric": "ARR", "expression": "$1M", "time_period": None}
                    pairs = [{"claim_excerpt": value, "claim": expression, "source": expression}]
                answer["findings"].append({
                    "field": name, "assessment": "unsupported" if inconsistent else "supported",
                    "supporting_slides": [1], "unnecessary_slides": [], "chart_derived_numbers": False,
                    "supporting_evidence": value, "unsupported_claims": [],
                    "source_evidence": [{"slide_number": 1, "quote": value, "numerical_pairs": pairs}],
                    "issues": [], "suggested_correction": None,
                })
        else:
            answer = {}
            for criterion, field in expected_fields.items():
                unresolved = scenario == "unresolved" and criterion == "sector_fit"
                answer[criterion] = {
                    "score": 0 if unresolved else 4, "reason": "Evidence gap." if unresolved else "Cited evidence.",
                    "evidence_status": "unresolved" if unresolved else "supported",
                    "slide_numbers": [] if unresolved else [1],
                    "evidence_ids": [] if unresolved else [f"{field}:1"],
                }
        return httpx.Response(200, json={
            "provider": "Mock", "choices": [{"message": {"content": json.dumps(answer)}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20, "cost": 0.01},
        })

    result = run_screening(path, config, transport=httpx.MockTransport(handle))
    persisted = json.loads((result.run_dir / "result.json").read_text(encoding="utf-8"))
    assert (result.run_dir / "pdf.json").exists()
    assert "mock-key" not in json.dumps(persisted)
    if scenario in ("extraction", "verification", "scoring"):
        assert result.failure.stage == scenario
        assert api_stages == ["extraction", "verification", "scoring"][:len(api_stages)]
        assert api_stages[-1] == scenario
        assert result.assessment_completeness == "failed"
        assert result.decision is None and persisted["decision"] is None
        assert result.human_review_required and result.total_api_cost is None
        return

    assert api_stages == ["extraction", "verification", "scoring"]
    assert result.total_api_cost == pytest.approx(0.03)
    assert [row.stage for row in result.stages] == [
        "pdf_processing", "extraction", "verification", "scoring_evidence", "scoring", "decision",
    ]
    assert result.extraction.facts.traction.evidence.please_verify is False
    assert not result.reliable_rejection
    if scenario == "unresolved":
        assert result.decision.verdict == "pass"
        assert result.assessment_completeness == "evidence_limited"
        assert result.scoring.unresolved_criteria == ("sector_fit",)
        assert result.human_review_required
    elif scenario == "manual_review":
        assert result.human_review_required and result.decision.review_flags
    else:
        assert result.decision.verdict == "advance"
        assert result.assessment_completeness == "complete"
        assert not result.human_review_required


def test_invalid_pdf_never_calls_api_and_runs_get_unique_records(tmp_path):
    env = tmp_path / ".env"
    env.write_text("OPENROUTER_API_KEY=mock-key\nOPENROUTER_MODEL=deepseek/deepseek-v4.1-flash\n", encoding="utf-8")
    config = PipelineConfig(env_path=env, results_dir=tmp_path / "runs")
    callback = lambda _: pytest.fail("Invalid PDF reached the transport")
    first = run_screening(tmp_path / "missing.pdf", config, transport=httpx.MockTransport(callback))
    second = run_screening(tmp_path / "missing.pdf", config, transport=httpx.MockTransport(callback))
    assert first.failure.stage == "pdf_processing"
    assert first.decision is None
    assert first.run_dir != second.run_dir
    assert (first.run_dir / "result.json").exists() and (second.run_dir / "result.json").exists()
