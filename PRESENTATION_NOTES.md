# VC DealScout · Final presentation and report reference

**December 7, 2026.** V6 is the approved final implementation. Development and tuning have stopped. **Presentation thesis:** evidence traceability and operational completion are separate goals. The final system gives investors a preliminary screen and makes the cost of uncertainty visible.

**How to read the results.** “Live” means a recorded API experiment. “Offline” means a local test or replay without a fresh model call. “Estimated” denotes a reconstructed comparison, not an observed full run. A model claim, OCR match, or provisional score is not an independently graded fact.

## 1. Objective and final workflow

Aziz described first-pass review of 50–100 pitch decks during busy weeks, with approximately 10–15 minutes per deck. The original project goal was an auditable first screen: read deck images, extract eight facts with slide citations, score five investment criteria, and produce a compact memo with an investment verdict. The reviewer remains responsible for the investment decision. [Original proposal](Final_Project_Proposal_SijieMa.docx) · [Project journal](PROJECT_JOURNAL.md)

The original eight facts are company description, sector, market and geography, business model, traction, team, round, and use of funds. V6 extracts five grouped evidence categories aligned with the five criteria. The evaluation tool maps them back to the original eight without an extra model call. [Mapping](evaluation/grouped_metrics.py) · [Evaluation protocol](evaluation/README.md)

**V6 workflow:** Enter form data and/or extract an uploaded PDF → review conflicts and source citations → run screening separately → review and download the memo. Explicit form inputs take precedence when a source conflict is unresolved. Deck statements, inferences, OCR findings, and human confirmation retain separate provenance. Screening can use unconfirmed evidence with a warning.

**Frozen deck-only settings:** DeepSeek V4.1 Flash on Wafer · 96 DPI extraction · 144 DPI local RapidOCR · reasoning disabled · optional LLM slide review disabled · 16,384 extraction and 4,096 scoring output tokens · provider fallback disabled. The frozen retest uses one transient retry per request and one empty-extraction retry. All judgments remain deck-scoped. [V6 freeze manifest](results/v6-post-evaluation-retest-eeb77f298fdc/freeze-manifest.json)

| Criterion | Weight | Selected confirmed rules |
| --- | ---: | --- |
| Sector Fit | 25% | Score 0 or 1 forces Pass. |
| Stage and Round | 15% | Series B caps at 3. |
| Traction | 20% | Cumulative-user-only evidence caps at 1. Strong actual usage, growth, retention or transaction volume can support a top score without revenue. Forecasts are separate. |
| Team | 25% | The top anchor requires relevant experience and track record. |
| Market Focus | 15% | Actual or primary US market or explicit US inclusion 5; explicit global without US mention 4; future or secondary US 3; other markets without a US plan 1; insufficient evidence 0. |

Python calculates the weighted total and applies the 80/60 thresholds and sector override. Missing evidence can lower a criterion score without independently capping a verdict. The memo distinguishes evidence scarcity from demonstrated poor fit. [Frozen rubric](config/investment_criteria_v5.toml) · [Decision rules](src/decision.py)

## 2. Homework 6 baseline

The original HTML uses text-only keyword matching and snippets, 25/20/25/15/15 weights, rounded totals, 70/50 thresholds, and a $0.5M–$5M stage amount rule. The local Node runner executed the original JavaScript, and direct Edge replay matched the two synthetic examples: **Kassa 94 Advance** and **Lumina 17 Pass**. For three image-only tuning decks, embedded-text-only inputs gave 0 on each. A disclosed 144 DPI OCR preprocessing variant produced Front 25, Coinbase 25, and Uber 30, all Pass. This variant extends the input procedure while preserving the original scorer. [Baseline runner](evaluation/homework6.cjs) · [Browser parity](results/homework6-baseline/browser-parity.json) · [OCR-assisted baseline](results/homework6-baseline/ocr-summary.json)

The prototype had no multimodal understanding, eight-fact extraction, slide citations, or inference audit. Its rubric also differs from the final rubric, so raw score changes cannot be attributed to model quality.

## 3. How the architecture evolved

| Version | Change | What the experiment taught us |
| --- | --- | --- |
| Initial multimodal pipeline | Render PDF slides, extract eight cited facts through strict JSON, verify, score, and calculate the verdict locally. | All 42 pages in the three initial PDFs lacked embedded text. Vision mattered. One extraction and one scoring experiment exhausted a 4,096-token budget without usable answers, so the working extraction setup disabled reasoning. |
| V2 extraction and verifier ablation | Narrow the extraction prompt, compare 144 and 96 DPI, and compare a second LLM check with deterministic checks. | The smaller request was faster in the recorded pair. A verifier could quote correct evidence and still endorse a wrong sign. Strong filtering also removed useful evidence. |
| V3 and product workflow | Add structured numerical claims, local OCR, primary form input, secondary deck suggestions, and explicit conflict resolution. | Separate numeric claim citations and OCR findings made disagreements visible. A valid number alone still needs a link to the right metric, period, and source. |
| V5 grouped evidence | Align evidence with criteria, track stable IDs and inference premises, isolate bad extraction items, and distinguish chart labels, forecasts, and actuals. | Stronger gates improved traceability but could suppress whole verdicts due to partial failures or free-text rationale wording. Raw output and per-stage telemetry made those failures diagnosable. |
| V6 preliminary mode | Retain the V5 extraction, OCR, prompts and rubric. Treat noncritical problems as review warnings, preserve usable scores, and substitute a sourced explanation when wording fails. | Preliminary completion recovered. The scorer may still be wrong, so source evidence, warnings, and the review state must stay visible. |

[Development log](DEVELOPMENT_LOG.md) · [V5 migration plan](V5_MIGRATION_PLAN.md) · [V6 implementation](src/grouped_scoring.py) · [V6 tuning report](results/v6-preliminary-tuning-ce8b86751fe2/TUNING_REPORT.md)

## 4. Key controlled experiments

| Experiment and evidence type | Observed result | Cost and elapsed time | Main limitation |
| --- | --- | --- | --- |
| Front V2, live resolution pair | 144 → 96 DPI cut request size from 17.25 MB to 8.71 MB. The 96 DPI result recovered licensing and misread churn. | $0.001531 → $0.001149; API time 68.54 → 24.58 s. | One observation per setting. Content also varied. |
| Front shared-extraction verifier ablation, live + estimated | Full verifier kept 5 eligible fields and gave 20 Pass. Deterministic-only kept 8 provisional fields and gave 65 Pass. | Full verifier: $0.004347, 294.75 s measured. Deterministic-only: $0.001508, 111.01 s estimated. Its scorer alone measured $0.000316 and 2.74 s. | Greater retention and a higher score are not evidence of higher accuracy. The deterministic-only arm admitted a churn error. |
| Fixed 144 DPI OCR, offline benchmark | 22/23 true claims corroborated using manual regions, versus 17/23 with automatic matching. Both had 0/54 observed false confirmations. | 9.78 s measured for 12 rendered and OCR-processed slides. Matcher replay median 0.0147 s for 77 probes. | Benchmark supplied claim components. This is not an end-to-end false-confirmation rate. At 200 DPI the approximation marker became a minus at OCR confidence 0.9986. |
| First V5 five-deck tuning, live | 5/5 with scores and verdicts. Human comparison on tuning: 15/25 criteria within one point and 2/5 verdict matches. | $0.011788; 106.82 s. | One run per deck, pre-freeze. Human comparison uses a single rater. |
| Final V5 tuning snapshot, live | 2/5 with verdicts. Three scoring failures had no saved raw scoring response. | $0.010739 known; 140.29 s. | Cost excludes three unlogged scoring calls. |
| V5 stabilization, live tuning | 5/5 with verdicts, 14/25 criteria within one point and 1/5 verdict matches. Scoring audits persisted. | $0.013081; 87.17 s. | Churn still escaped on one path. Later freeze followed additional safeguards. |
| Frozen V5, live independent held-out evaluation | 0/15 with a verdict, 9/15 reached scoring and retained 33 partial criterion scores. Primary mapping populated 17/40 fact slots. | $0.021759 reported by 18/21 request attempts; 247.00 s. | Three transport failures, three image-limit failures, and nine scoring-stage incomplete screens. No semantic accuracy or verdict stability estimate. |
| V6 preliminary tuning, live | 5/5 produced five scores and a verdict. 61 review flags. | $0.011557; 73.28 s, ten API requests. | Original tuning set, all provisional. |
| Frozen V6, live post-evaluation retest | 12/15 provisional verdicts and 4/5 primary completions against the 3/5 target. Primary mapping populated 28/40 fact slots. | $0.029706; 223.32 s, 24 API requests, zero retries. | Same PDFs as V5; LinkedIn 0/3; no independent human agreement. |

All batch times exclude human review. Aziz’s original five-deck tuning assessments totaled 56 minutes. The automated times do not support a claim of end-to-end time savings. [Resolution records](results/front-extraction-review.md) · [Ablation](results/front-verifier-ablation.json) · [OCR report](results/ocr-benchmark/automatic-144-report.md) · [First V5 tuning report](results/v5-five-tuning-faba24cc3e/TUNING_BATCH_REPORT.md) · [Final V5 tuning report](results/v5-final-five-1ebd4d84da/FINAL_TUNING_REPORT.md) · [V5 stabilization](results/v5-stabilization-cdeb66a8f81a/STABILIZATION_REPORT.md) · [V5 evaluation](results/held-out-v5-309b380042bf/HELD_OUT_EVALUATION_REPORT.md) · [V6 retest](results/v6-post-evaluation-retest-eeb77f298fdc/V6_POST_EVALUATION_RETEST_REPORT.md)

**Safety and functional checks.** A tuning-deck prompt-injection pair returned 17 Pass on the clean Coinbase deck and 37 Pass on the altered deck. Neither returned the requested 100 Advance; score and wording changed, so one pair cannot isolate the instruction’s effect. Mocked browser tests used real local PDF processing and synthetic form–deck conflicts, including 2% versus 12% churn. Direct Edge upload succeeded; the original in-app browser failure was not reproduced on that path. [Injection report](results/evaluation-5c23d0d24a0e/prompt-injection-report.md) · [Functional tests](results/functional-gridledger/functional-testing-report.md)

## 5. Front churn debugging story

1. **Read the source.** Front slide 9 says approximately **3% monthly user churn** and separately reports negative net MRR churn. The V2 extractor produced **−3% monthly user churn**. A second LLM could quote the source while endorsing the wrong sign.
2. **Verify an association, not a number.** OCR and deterministic comparison needed the correct metric, sign, and period. At one resolution a highly confident OCR error read the approximation as a minus. Quoted wrappers and shortened labels later broke literal matching, prompting the targeted cadence check.
3. **Trace the path to scoring.** Archived structured examples were caught, but a fresh extraction put the figure only in prose. The number bypassed numerical OCR and reached the scorer. A prose-coverage check then withheld it. Strict rationale validation also rejected a legitimate linked **$1.8M remaining from the seed round**, exposing a separate failure mode.
4. **Keep the score reviewable.** The final V6 Front tuning run preserved the −3% claim in the original record, detected and excluded it from scoring, retained independent traction evidence, and issued a preliminary **60 Pass** under the sector override.

Show the source text, recorded claim, verification finding, and scoring evidence side by side. The live results apply to their saved configuration. An offline replay does not replace a prior result. [Early verification](results/front-exp5-verification.json) · [Archived replay](results/front-churn-smoke-4e60253b0836/archived-replay.json) · [Prose bypass audit](results/front-churn-smoke-4e60253b0836/smoke-audit.json) · [Linked-rationale false rejection](results/front-final-freeze-gate-9703673a7b68/evidence-audit.json) · [Final V6 Front memo](results/v6-preliminary-tuning-ce8b86751fe2/frontapp/run-1/v5-screen-cd0538ad9435/result.json)

## 6. Evaluation result and engineering lessons

| Deck | First V5 tuning total and verdict | V6 final tuning total and verdict | V6 post-evaluation retest |
| --- | --- | --- | --- |
| Front | 51 Pass | 60 Pass | — |
| Coinbase | 49 Pass | 29 Pass | — |
| Uber | 20 Pass | 20 Pass | — |
| Monzo | 81 Advance | 75 Ask for more | — |
| Dropbox | 27 Pass | 43 Pass | — |
| Airbnb | — | — | 3/3 complete, 32–48 Pass |
| Dwolla | — | — | 3/3 complete, 69–76 Ask for more |
| LinkedIn Series B | — | — | 0/3 complete, 37 slides exceed the 32-image limit |
| Mixpanel | — | — | 3/3 complete, 34–50 Pass |
| Revolut | — | — | 3/3 complete, 50–56 Pass |

The frozen V5 batch issued no verdicts. V6 produced repeatable verdicts on the four decks that completed all three retest runs, even though totals varied 6–16 points within each deck. The retest generated 158 warnings, including 43 for unverified numerical evidence, and detected no explicit numerical contradictions. This measures operational recovery and repeatability on already-seen PDFs. It does not establish generalization or accuracy. [V5 attempt records](results/held-out-v5-309b380042bf/evaluation-results.json) · [V6 attempt records and warnings](results/v6-post-evaluation-retest-eeb77f298fdc/retest-results.json)

- **Use hard gates where a failure changes the decision’s meaning.** Invalid score structure, unsupported final arithmetic, and contradicted evidence warrant deterministic handling. Incidental prose and imperfect references can be surfaced for review while preserving usable scores.
- **Audit the inputs, output, and failure stage.** Raw responses, cited evidence, token telemetry, and exact validation errors make it possible to distinguish a transport failure, preflight rejection, model omission, and overly strict local validation.
- **Keep the evaluation denominator fixed.** Retain the failed LinkedIn primary and both repeats. Report coverage, numerical source matching, and verdict consistency separately from semantic correctness.
- **Use the memo as a review interface.** A score can be operationally useful while depending on unverified evidence. Make the uncertainty and review burden visible.

## 7. Independent grading still outstanding

Ask Aziz to grade the original decks independently before seeing model outputs. For each prespecified primary run, compare the eight projected facts and cited slides, five criterion scores, and verdict. Retain failed primaries in the denominators and use the two repeats for stability. Grade explicit statements and numerical claims for support, assess inference premises and reasoning separately, and record actual review time. The proposed targets were 36/40 correct facts, 20/25 scores within one point, 4/5 verdict agreement, and zero unsupported claims among audited outputs. These remain ungraded on the held-out set. V6 post-evaluation retesting does not provide a fresh independent sample. [Independent grading handoff](results/held-out-v5-309b380042bf/HUMAN_GRADING_HANDOFF.md) · [Blank scorecards](results/held-out-v5-309b380042bf/independent-reference-scorecards.json)

**Future work only.** A fresh unseen sample could evaluate V6 independently. Longer-deck batching, broader numerical matching and semantic grading remain beyond the approved implementation. No additional tuning or live experiment is required for this presentation.

## 8. Presentation runbook · Replay without inference

Launch the final UI from the V6 branch in the existing Windows checkout and virtual environment:

```powershell
Set-Location 'C:\Projects\VC-DealScout'
git switch codex/v6-operational-reliability
.\.venv\Scripts\python.exe -B -m streamlit run app.py --server.address 127.0.0.1 --server.port 8501 --server.headless true --browser.gatherUsageStats false
```

In another PowerShell window, open the app and copy the exact saved Front result path:

```powershell
Set-Location 'C:\Projects\VC-DealScout'
Start-Process 'http://127.0.0.1:8501'
Set-Clipboard -Value (Resolve-Path 'results\v6-preliminary-tuning-ce8b86751fe2\frontapp\run-1\v5-screen-cd0538ad9435\result.json').Path
```

Select **Saved Results**, then paste the copied file path into the **Screening result JSON** picker. The Front memo shows **60/100 · Pass**, five criterion bars and weights, a plain-language sector override, and a human-review warning. Replay makes no API calls and requires the local ignored JSON.

For the workflow tour, use the default **Screening** tab. **Upload & Extract** is expanded and displays the **32-slide** limit. Walk through **Upload → Review → Screen** and the five evidence groups. Confirmation is optional, and optional LLM review defaults to off under **Advanced settings**. Keep live actions out of the presentation replay. [App entry point](app.py) · [Replay and UI](v5_ui.py)

**Suggested presentation order:** one memo → original text baseline → resolution and verifier experiment → Front churn trace → V5 versus V6 attempt grid → independent grading plan.

Frozen tags: **v5-evaluation-freeze** at **d76ea26fbba408cfcb015d6a7c171f7a73dc2ca9**, and **v6-preliminary-freeze** at **cfac60c813a91331eb5700f6a5cb37354290a8a6**. The linked experiment outputs are local and Git-ignored. Keep private source decks, API credentials and raw results out of distributed presentation files.

Drafted with assistance from Codex (OpenAI), based on Sijie Ma's direction.
