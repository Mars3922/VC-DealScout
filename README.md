# VC DealScout

VC DealScout is a Yale Introduction to AI Applications course project. The app screens a company using manual evidence, a pitch deck, or both. It produces a preliminary memo with five weighted criterion scores, a recommendation, cited evidence, and review warnings.

## Launch the final app

From PowerShell in the Windows checkout of the final V6 branch:

```powershell
Set-Location 'C:\Projects\VC-DealScout'
.\.venv\Scripts\python.exe -B -m streamlit run app.py --server.address 127.0.0.1 --server.port 8501 --server.headless true --browser.gatherUsageStats false
```

Open [the local app](http://127.0.0.1:8501). **Screening** opens by default.

1. **Upload.** Open **Upload & Extract** and choose a PDF of up to **32 slides**, or enter evidence manually. **Optional LLM slide review** is off by default in **Advanced settings**.
2. **Review.** The five criterion groups show deck statements, slide references, and verification status. Manual evidence can be added or edited in each group. Confirmation is optional, with individual and bulk controls. Resolve source conflicts individually.
3. **Screen.** Click **Run screening**. The memo shows the company, weighted score, recommendation, five score bars and weights, and a human-review warning. Expand the details to see explanations, sources, review flags, and missing information.

Use **Download result** to save the memo as JSON. To replay it without inference, open **Saved Results** and upload the JSON under **Screening result JSON**. The local Front example is available when the ignored result file is present. [Saved Front result](results/v6-preliminary-tuning-ce8b86751fe2/frontapp/run-1/v5-screen-cd0538ad9435/result.json) · [Presentation replay commands](PRESENTATION_NOTES.md#8-presentation-runbook--replay-without-inference)

This checkout uses Python 3.12 and its existing virtual environment. For a fresh environment, create one with `python -m venv .venv`, then install `requirements.txt`. For live screening, create a local `.env` from `.env.example`, set `OPENROUTER_MODEL=deepseek/deepseek-v4.1-flash`, and set `OPENROUTER_API_KEY` privately. A clean Git checkout excludes local credentials, PDFs, and saved results. Stop Streamlit with Ctrl+C in the launching terminal.

### Optional local OCR

To enable OCR in the normal app environment, install the tested Windows x64 CPU packages after setting up the base environment:

```powershell
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: -r requirements-ocr.txt
```

RapidOCR 3.10.0 ships the required models. Use the headless OpenCV package and avoid installing a second OpenCV distribution in that environment. On the original environment the missing wheels were about 77 MB compressed. The existing benchmark installation stays isolated under ignored results. If RapidOCR or its bundled models are unavailable in the app environment, screening still works and records numerical claims for manual review.

## Project structure

| File or directory | Responsibility |
| --- | --- |
| `src/pdf_processor.py` | Render each PDF page in memory and retain embedded text and one-based slide numbers. |
| `src/llm_client.py` | Load local OpenRouter settings, issue multimodal or text requests, validate strict JSON, and record usage safely. |
| `src/extractor.py` | Extract company description, sector, market and geography, business model, traction, team, round, and use of funds, with citations for stated facts. |
| `src/ocr_evidence.py`, `src/evidence_matcher.py` | Run local 144 DPI OCR on cited slides and compare numerical claims with their associated text and layout. |
| `src/profile_merge.py` | Preserve form and deck values, confirmation history for accepted suggestions, supporting slides, OCR findings, and source conflicts. |
| `src/verifier.py` | Validate citations, check numerical expressions, and request an advisory review of cited slide images. Preserve findings separately from extraction. |
| `src/scorer.py` | Prepare eligible claims, preserve review flags, and score each configured criterion from 0 to 5 using text only. |
| `src/decision.py` | Calculate the weighted total and apply verdict thresholds and overrides in Python. |
| `src/schemas.py` | Define shared data structures for slides, extracted facts, evidence, and scores. |
| `src/pipeline.py` | Run stages in sequence, save unique checkpoints, and track completeness, failures, and per-call metrics. |
| `app.py`, `v5_ui.py` | Provide the unified preliminary screening UI, memo, JSON download, and Saved Results replay. |
| `src/v5_pipeline.py`, `src/grouped_scoring.py` | Run grouped screening, preserve provenance, and apply the selected validation policy. |
| `prompts/` and `config/` | Maintain prompt templates and investment criteria outside Python code. |
| `data/tuning/` and `data/held_out/` | Store the tuning and held-out datasets and ratings locally. |
| `tests/` and `results/` | Hold code tests and local evaluation outputs, respectively. |

## Final configuration and reproducibility

The app uses grouped deck extraction at 96 DPI, fixed 144 DPI local OCR, a separate text-only scoring call, and deterministic verdict calculation. Scores are preliminary and require human review. The memo preserves unverified evidence, review findings, and the reasons for an override. The default workflow uses the confirmed rubric in [investment_criteria_v5.toml](config/investment_criteria_v5.toml). Weights are 25/15/20/25/15, cutoffs are 80 and 60, and Sector Fit 0 or 1 forces Pass.

The tags `v5-evaluation-freeze` and `v6-preliminary-freeze` preserve the evaluation implementations. The final UI on the V6 branch adds presentation changes. Legacy code and raw historical results remain available internally. [V6 freeze manifest](results/v6-post-evaluation-retest-eeb77f298fdc/freeze-manifest.json)

## Tests and evaluation

```powershell
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider tests
```

Tests use synthetic PDFs, mocked API responses, and local saved results. They cover input and replay, evidence grouping, conflict handling, confirmation, numerical review, and legacy workflows. The [evaluation guide](evaluation/README.md) describes the text-only baseline, the frozen V5 evaluation, and the V6 post-evaluation retest. Independent human grading remains outstanding. [Consolidated results](PRESENTATION_NOTES.md)

Drafted with assistance from Codex (OpenAI), based on Sijie Ma's direction.
