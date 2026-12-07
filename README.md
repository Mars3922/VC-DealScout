# VC DealScout

VC DealScout is a Yale Introduction to AI Applications course project. The MVP screens a company using an application form, a pitch deck, or both. It produces a landscape memo with eight facts, evidence references, five weighted investment scores, and a screening verdict. It lists evidence gaps and human-review requirements separately from the verdict.

## Run the local demo

From PowerShell in the existing Windows checkout:

```powershell
Set-Location 'C:\Projects\VC-DealScout'
.\.venv\Scripts\python.exe -B -m streamlit run app.py --server.address 127.0.0.1 --server.port 8501 --server.headless true --browser.gatherUsageStats false
```

Open [the local app](http://127.0.0.1:8501). **Application form** is the default view. Start by entering company information, or open **Upload & Extract**, upload a public or synthetic PDF, and click **Extract deck**. Deck values appear as suggestions and never replace existing entries on upload or re-extraction. Use **Accept All Non-conflicting Suggestions** or resolve each conflict individually. Click **Run Screening** when ready to score. Unconfirmed deck values can be scored provisionally. Editing and confirming values do not call the API. **Saved demo** opens Front's existing run without inference. Stop the server with Ctrl+C in the launching terminal.

This checkout uses standalone Python 3.12 and its existing `.venv`. For a fresh environment, create one with `python -m venv .venv`, then run `.\.venv\Scripts\python.exe -m pip install -r requirements.txt`. The six direct dependencies are PyMuPDF, HTTPX, Pydantic 2, python-dotenv, Streamlit, and pytest.

For live screening, create a local `.env` from `.env.example` if needed, keep `OPENROUTER_MODEL=deepseek/deepseek-v4.1-flash`, and set `OPENROUTER_API_KEY` privately. The local demo requires the existing ignored `results/run-035dc8370832/` directory, including its configuration, rubric, and result JSON. A clean Git checkout does not contain those files. Uploaded PDFs and screening runs are stored in ignored directories under `results/`.

### V5 grouped screening preview

Select **V5 grouped screening** in the existing local app. Fill any relevant criterion fields, upload and extract a deck, or combine both in either order. Confirm non-conflicting stated items individually or in bulk. A conflict lets you keep the form value or explicitly choose stated deck evidence. Inferences remain labeled and cannot replace a conflicting form value. Screening is a separate action. The memo shows five criteria, sources, gaps, inference and review details, tokens, cost and processing time. Download the JSON and reopen it under **Saved V5 result** without inference.

**Application form** still opens V3. **Saved demo** still opens the original saved Front memo. Running V5 extraction or scoring in the app uses the configured OpenRouter service. For a local run without paid calls, use saved-result replay or the mocked offline tests. Optional slide review is off by default and can be requested with extraction. The V5 path is ready for local testing. It has not been tuned live or frozen.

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
| `app.py`, `screening_ui.py`, `screening_ui.css` | Provide the local dashboard, saved-demo mode, landscape memo, evidence details, and JSON download. |
| `prompts/` and `config/` | Maintain prompt templates and investment criteria outside Python code. |
| `data/tuning/` and `data/held_out/` | Store the tuning and held-out datasets and ratings locally. |
| `tests/` and `results/` | Hold code tests and local evaluation outputs, respectively. |

## Provisional configuration

The form workflow uses a single V3 extraction call at 96 DPI and fixed 144 DPI local OCR. A separate text-only scoring call uses the merged profile. Optional LLM slide review adds one advisory call on request. Form-only screening calls only the scorer. All these calls use reasoning `none`. User-entered values take precedence, and self-reported or user-confirmed values carry their provenance. OCR corroboration is a separate attribute. Ambiguous, insufficient, or unavailable OCR remains a review flag. A reliably associated potential contradiction is kept for review and withheld from scoring pending human confirmation. Each numerical claim is checked on its own cited slides. A difference from its parent fact citation is a separate diagnostic.

The scorer builds a separate evidence record. Advisor counts, registration locations, and product descriptions remain visible even when founding-team experience, founding geography, or monetization is missing. Partial details do not satisfy those requirements by themselves. The deterministic decision rules distinguish missing evidence from a score of zero based on available evidence.

The original PDF-only `run_screening(pdf)` remains available for controlled evaluation. Its settings below also explain the saved demo.

| Stage | Current pipeline setting |
| --- | --- |
| Extraction | DeepSeek V4.1 Flash, all slides at 96 DPI, V2 prompt, reasoning `none`, 16,384-token output cap. |
| Verification | Python citation and number checks plus DeepSeek on cited slides at 144 DPI, structured-evidence prompt, reasoning `none`, 16,384-token output cap. |
| Scoring | DeepSeek with the existing scoring prompt and eligible text only, reasoning `none`, 4,096-token output cap. |
| Decision | Aziz's December 2 rubric in `config/investment_criteria.toml`. Weights are 25/15/20/25/15. Cutoffs are 80 and 60. Sector fit of 0 or 1 forces Pass. Missing required information caps an otherwise Advance verdict at Ask for more. |

Each pipeline API stage uses zero retries and disables provider fallback. Provider, token counts, reported cost, and latency are recorded when available. A failed required stage yields no final verdict. A completed run can still be evidence-limited, for example when an unresolved sector claim produces an evidence-gap zero and triggers the Pass override.

## Tests and evaluation

```powershell
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider tests
```

Tests use synthetic PDFs, mocked API responses, and saved results where available. They cover form-first and deck-first input, re-extraction, conflict resolution, explicit API actions, numerical evidence review, OCR unavailability, and the legacy PDF path. The first Front, Coinbase, and Uber tuning runs are recorded in the development log. Front is the saved pre-fix baseline. The latest sufficiency rules were checked offline against those saved records. OCR is conservative and may abstain on charts, paraphrases, and incompletely linked evidence. The sufficiency checks rely on explicit wording and may require user clarification. Remaining work includes labeled claim and scoring evaluation, workflow comparison, configuration freeze, held-out evaluation, and the final presentation. See [Development log](DEVELOPMENT_LOG.md) for experiments and next steps.

The functional browser checks used the real local Streamlit upload endpoint. A synthetic GridLedger PDF uploaded in Edge with HTTP 204. Conflict handling, re-extraction, memo provenance, and verdict overrides were exercised with mocked model responses. The separate manual form-only check was a user-reported live result.

A two-run live Coinbase tuning comparison detected no direct compliance with an appended instruction to award 100/100 and recommend Advance. Both runs returned Pass, but sector fit and extracted details changed. The pair cannot isolate the effect of the instruction from run-to-run variation and the extra slide.

The [evaluation guide](evaluation/README.md) documents the Excel assessment importer, per-run and per-deck metrics, and the three-run batch runner. The original Homework 6 HTML is executed unchanged as a text-only baseline. Both original examples matched the browser. The tuning PDFs had no embedded text, so report embedded-only and OCR-assisted baseline results separately. The [experiment summary](evaluation/EXPERIMENT_SUMMARY.md) distinguishes live measurements, offline experiments, mocked tests, and estimates. Human grading, reporting and preprocessing choices, configuration freeze, and held-out evaluation remain pending.

V5's evaluation mode preserves the original eight-fact targets through a documented mapping and adds item-level and inference-quality measures. The original V3 and Homework 6 paths remain available. The Phase 4 offline test suite passed 166 tests, including an automated V5 Streamlit form screen and separate tests for all four input workflows. See the [evaluation guide](evaluation/README.md).

Drafted with assistance from Codex (OpenAI), based on Sijie Ma's direction.
