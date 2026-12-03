# VC DealScout

VC DealScout is a Yale Introduction to AI Applications course project. The MVP screens one startup pitch deck PDF at a time and produces a landscape memo with eight extracted facts, slide citations, five weighted investment scores, and a screening verdict. It lists evidence gaps and human-review requirements separately from the verdict.

## Run the local demo

From PowerShell in the existing Windows checkout:

```powershell
Set-Location 'C:\Projects\VC-DealScout'
.\.venv\Scripts\python.exe -B -m streamlit run app.py --server.address 127.0.0.1 --server.port 8501 --server.headless true --browser.gatherUsageStats false
```

Open [the local app](http://127.0.0.1:8501). **Saved demo** opens Front's existing run and makes no inference requests. Choose **Upload a deck** and click **Run Screening** to run a new screening on a public or synthetic PDF. The app shows pipeline progress, evidence gaps, API usage, and a JSON download. Stop the server with Ctrl+C in the launching terminal.

This checkout uses standalone Python 3.12 and its existing `.venv`. For a fresh environment, create one with `python -m venv .venv`, then run `.\.venv\Scripts\python.exe -m pip install -r requirements.txt`. The six direct dependencies are PyMuPDF, HTTPX, Pydantic 2, python-dotenv, Streamlit, and pytest.

For live screening, create a local `.env` from `.env.example` if needed, keep `OPENROUTER_MODEL=deepseek/deepseek-v4.1-flash`, and set `OPENROUTER_API_KEY` privately. The local demo requires the existing ignored `results/run-035dc8370832/` directory, including its configuration, rubric, and result JSON. A clean Git checkout does not contain those files. Uploaded PDFs and screening runs are stored in ignored directories under `results/`.

## Project structure

| File or directory | Responsibility |
| --- | --- |
| `src/pdf_processor.py` | Render each PDF page in memory and retain embedded text and one-based slide numbers. |
| `src/llm_client.py` | Load local OpenRouter settings, issue multimodal or text requests, validate strict JSON, and record usage safely. |
| `src/extractor.py` | Extract company description, sector, market and geography, business model, traction, team, round, and use of funds, with citations for stated facts. |
| `src/verifier.py` | Validate citations, check numerical expressions, and request an advisory review of cited slide images. Preserve findings separately from extraction. |
| `src/scorer.py` | Prepare eligible claims, preserve review flags, and score each configured criterion from 0 to 5 using text only. |
| `src/decision.py` | Calculate the weighted total and apply verdict thresholds and overrides in Python. |
| `src/schemas.py` | Define shared data structures for slides, extracted facts, evidence, and scores. |
| `src/pipeline.py` | Run stages in sequence, save unique checkpoints, and track completeness, failures, and per-call metrics. |
| `app.py`, `screening_ui.py`, `screening_ui.css` | Provide the local dashboard, saved-demo mode, landscape memo, evidence details, and JSON download. |
| `prompts/` and `config/` | Maintain prompt templates and investment criteria outside Python code. |
| `data/tuning/` and `data/held_out/` | Store the tuning and held-out datasets and ratings locally. |
| `tests/` and `results/` | Hold code tests and local evaluation outputs, respectively. |

## Provisional configuration

The current production pipeline includes the LLM verifier. The architecture ablation compared it with Python-only verification using a saved extraction. Architecture selection is open.

| Stage | Current pipeline setting |
| --- | --- |
| Extraction | DeepSeek V4.1 Flash, all slides at 96 DPI, V2 prompt, reasoning `none`, 16,384-token output cap. |
| Verification | Python citation and number checks plus DeepSeek on cited slides at 144 DPI, structured-evidence prompt, reasoning `none`, 16,384-token output cap. |
| Scoring | DeepSeek with the existing scoring prompt and eligible text only, reasoning `none`, 4,096-token output cap. |
| Decision | Aziz's December 2 rubric in `config/investment_criteria.toml`. Weights are 25/15/20/25/15. Cutoffs are 80 and 60. Sector fit of 0 or 1 forces Pass. Missing required information caps an otherwise Advance verdict at Ask for more. |

Each pipeline API stage uses zero retries and disables provider fallback. Provider, token counts, reported cost, and latency are recorded when available. A failed required stage yields no final verdict. A completed run can still be evidence-limited, for example when an unresolved sector claim produces an evidence-gap zero and triggers the Pass override.

## Tests and evaluation

```powershell
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider
```

Tests use synthetic PDFs, mocks, and saved results where available. Complete the multi-deck tuning and architecture comparison before freezing configuration. Keep tuning decks separate from held-out decks, then evaluate the frozen system against Aziz's judgments and the Homework 6 baseline. See [Development log](DEVELOPMENT_LOG.md) for the experiment results, open issues, and evaluation plan.

Drafted with assistance from Codex (OpenAI), based on Sijie Ma's direction.
