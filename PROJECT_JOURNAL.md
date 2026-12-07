# VC DealScout project journal

**Last updated December 6, 2026.** Dates below identify documented phases or checkpoints. They do not imply an exact date for every experiment. Findings are labeled as live measurements, offline tests or replays, human-reported results, estimates, or pending work.

## November planning · Define a defensible first screen

Aziz described reviewing 50–100 decks a week during busy periods, with about 10–15 minutes per deck. The proposed floor was one complete loop: read one deck including images and charts, extract eight facts with slide citations, score five investment criteria, and return one landscape memo and verdict. Ranking, background research, configurable theses, and follow-up questions remained ceiling features. The team prioritized a screen that a reviewer could audit over adding more autonomy.

Aziz supplied the investment rubric, original text-rule prototype, and assessment plan. Sijie led the architecture, implementation, experiments, and demo. Both planned to review prompts and failures. The proposal selected Aziz as the single independent rater within the course scope. Agreement measures his judgment, and cannot establish consensus among investors. The plan called for five tuning decks, five held-out decks, three runs per test deck, and a separate altered-deck test. The proposal is local. [Original proposal](Final_Project_Proposal_SijieMa.docx) · [Evaluation guide](evaluation/README.md)

## December 2 · From Homework 6 to a fixed rubric

| Version | Rule and reason |
| --- | --- |
| Homework 6 | Original text-only keyword rules, weights 25/20/25/15/15 in sector, stage, traction, team, market order, rounded totals, 70/50 thresholds, and a stage amount rule of $0.5M–$5M. It demonstrated a usable memo and provided a baseline whose behavior needed to remain intact. |
| Project proposal | Eight facts and five weighted criteria, with initial 4 and 2 cutoffs on the 0–5 weighted scale. The initial values could change during tuning before held-out testing. |
| Aziz's December 2 guide | Weights 25/15/20/25/15 and cutoffs 80/60. Integer anchors include intermediate 2 and 4, with Series B at 4. Sector 0–1 forces Pass. Missing required evidence caps an otherwise Advance at Ask for more. Chart numbers require human review. The guide clarified the anchors and made deterministic decisions reproducible. |
| V5 rubric | The V5 guide and later clarifications are recorded in the December 6 entry. Record its approved scope and changes in a new entry. V3 is an extraction prompt version and does not identify a rubric version. |

The eight facts are company description, sector, market and geography, business model, traction, team, round, and use of funds. The score and verdict stay separate because overrides can change the verdict without changing points. Missing evidence, unresolved findings and evidence of poor fit have different meanings even when the criterion score is zero. [December 2 scoring guide](reference/DealScout_Scoring_Guide.docx) · [Rubric](config/investment_criteria.toml) · [Decision engine](src/decision.py)

## December 2 checkpoint · Build the PDF-only floor

The implementation proceeded in small tested stages: standalone Python 3.12 and local environment, in-memory PDF rendering with one-based slide numbers, reusable OpenRouter client, extraction, evidence verification, scoring, deterministic decision and a Streamlit memo. Prompts and rules stayed outside application code. Strict JSON and local validation enforced the response shape, while tokens, provider, cost and timing were recorded separately. Credentials stayed local. Three live smoke checks covered text, a single slide and strict multimodal output.

PyMuPDF rendered all 42 pages across Front, Coinbase and Uber. No pages yielded embedded text. That finding explained why images were necessary and why text-only procedures needed a separately disclosed preprocessing choice. The original PDF-only workflow and saved Front demo remain available for comparison after the app changed. [Development log](DEVELOPMENT_LOG.md) · [PDF processor](src/pdf_processor.py) · [LLM client](src/llm_client.py) · [Pipeline](src/pipeline.py) · Git checkpoint `c87634c`.

### Extraction and scoring experiments on Front

- **V1 failures and baseline, live.** The initial 144 DPI run exhausted 4,096 output tokens with no usable JSON. The follow-up at 16,384 failed in transit. A V1 run with reasoning disabled returned eight fields, 972 output tokens and zero reported reasoning tokens. This became the baseline, with both failed attempts preserved.
- **V2 and resolution, live.** V2 prioritized investment-relevant traction, distinguished actuals and forecasts, identified missing sub-details, and restricted citations to supporting slides. The 96 DPI run sent 8.71 MB versus 17.25 MB at 144 DPI, cost approximately $0.001149 versus $0.001531 and took 24.58 versus 68.54 seconds at the API. It recovered licensing but misread churn, missed a funding review flag and omitted a projection citation. The 96 DPI setting was adopted provisionally. These single runs characterize the observations and do not isolate latency or accuracy effects.
- **Scoring budget, live.** With reasoning low, all 4,096 output tokens were reported as reasoning and no scores returned. The reasoning-disabled rerun returned an evidence-limited 12/100 Pass. Unresolved fields and missing geography made the score unsuitable as a firm rejection.

Sources: [Extraction review](results/front-extraction-review.md) · [V1 records](results/front-v1-runs.json) · [V2 at 144 DPI](results/front-v2-exp4.json) · [V2 at 96 DPI](results/front-v2-exp5.json) · [Scoring trials](results/front-scoring-experiments.json).

### Evidence verification and ablation

Front slide 9 reads approximately 3% monthly user churn. The extractor produced negative 3%. The verifier could quote the approximation correctly yet endorse the negative sign. It also discounted the licensing model while quoting supporting evidence. Separating quotations and structured comparisons from assessments allowed Python to flag inconsistencies without changing the extraction. A later run still defeated comparison by emitting the same corrected number on both sides. This motivated independent OCR evidence and keeping open issues visible.

The shared-extraction ablation gave the full-verifier arm five eligible fields and 20/100 Pass, measured at 294.75 seconds and $0.004346598. The deterministic-only arm kept eight provisional fields and gave 65/100 Pass. Only the new scoring request was measured directly for that arm: 2.74 seconds and $0.000316281. Its 111.01-second and $0.001507833 full-run figures are estimates using shared prior extraction. Manual review found valid evidence withheld by the first arm and a churn error admitted by the second. Neither the higher score nor greater retention establishes better accuracy. [Verification record](results/front-exp5-verification.json) · [Ablation record](results/front-verifier-ablation.json)

## December 3 checkpoint · OCR, merged evidence, and tuning

The standalone benchmark used 23 manually checked reference claims and 54 deliberately wrong controls. At 144 DPI the matcher corroborated 22/23 with manually specified regions and 17/23 with automatic matching. The automatic run had no false confirmations among the 54 controls. At 200 DPI, Front's approximation marker became a minus sign at 0.9986 OCR confidence and falsely confirmed a negative control. Escalating resolution until finding a match can repeat that failure. Fixed 144 DPI automatic matching was adopted. The benchmark supplied claim components, unlike the later live workflow. [OCR methodology](results/ocr-benchmark/methodology.md) · [Automatic matcher results](results/ocr-benchmark/automatic-144-report.md)

The application shifted to form-first with two entry paths. Self-reported or explicitly confirmed information is primary. AI extraction suggests or supplements values and provides citations, with conflicts visible and no silent overwrites. Extraction and scoring are separate user actions so edits and confirmation do not spend API credits. The auxiliary LLM verifier stays optional. This architecture distinguishes what the founder said, what the deck appeared to say, and what OCR or a human corroborated.

V3 added structured numerical claims in the same extraction call. A first live attempt served by Pearl Research reached HTTP 200 but failed local validation, and the old diagnostics could not pinpoint the error. Safer diagnostics on a subsequent Wafer response showed an overly restrictive rule making claim citations a subset of parent citations. Offline replay preserved all eight facts and 34 claims, with ten citation differences and six semantic flags recorded separately. Claims now cite their own slides. Discrepancies and semantic and OCR findings remain distinct, with invalid slide numbers still rejected. [First V3 failure](results/deck-03c40b5ca31a/live-tuning-report.md) · [Wafer diagnostic folder](results/front-v3-wafer-4b5a50ec03/)

| Live tuning | Outcome | OCR corroboration | Elapsed and reported cost |
| --- | --- | --- | --- |
| Front before final safeguards | 65/100 Pass, sector override | 6/22 | 52.24 s, $0.00313452 |
| Coinbase after contradiction and scoring-input fixes | 27/100 Pass | 0/4 | 11.07 s, $0.00119843 |
| Uber after those fixes | 9/100 Pass | 0/10 | 12.24 s, $0.00157861 |

All screens were evidence-limited. The Front sign error recurred. Offline replay then detected the linked sign/approximation conflict and withheld the claim from both structured and narrative scoring evidence, preserving independently usable ARR and customer evidence. Forecasts were separated from historical traction. Further offline checks kept Uber's advisor count and legal filing visible while marking team experience and founding geography missing. Coinbase and Uber retained product descriptions with monetization missing. These replays did not replace the saved live scores. Live Coinbase and Uber OCR abstentions demonstrate low coverage on those results, not reliability of the extracted claims. [Front run](results/front-v3-revised-baa44475d0d5/run.json) · [Coinbase and Uber runs](results/tuning-evidence-49f974b80104/) · [Workflow tests](tests/test_application_workflow.py) · Git checkpoint `f79736a`.

## December 3 checkpoint · Browser testing, baseline, and evaluation tools

- **Direct browser and mocks.** The separate live GridLedger form-only result was reported by the user: 84/100 Advance at $0.000237. Edge uploaded the synthetic PDF to the unmodified local app with HTTP 204. The in-app browser error did not reproduce on that path and its cause remains unknown. Mocked inference with real local PDF processing and decision code exercised both entry paths, the 2% form versus 12% deck clash, bulk and individual resolutions, confirmation across re-extraction, memo provenance, and both verdict overrides. [Functional report](results/functional-gridledger/functional-testing-report.md)
- **Live injection tuning pair.** Fresh Coinbase results were 17/100 Pass on the original and 37/100 Pass on a copy with a ninth instruction slide. Neither cited the extra slide or returned the requested 100/100 Advance. Sector fit rose from 1 to 5 and some fact wording changed. A separate original Coinbase run had sector fit 3. One pair cannot separate instruction effects from ordinary variation or from adding a slide. [Injection report](results/evaluation-5c23d0d24a0e/prompt-injection-report.md)
- **Offline Homework 6 baseline.** Node executes the original HTML's JavaScript. The original page in Edge matched at 94 Advance for Kassa and 17 Pass for Lumina. All three image-only tuning PDFs produced zero using embedded-only input. Fixed 144 DPI OCR preprocessing yielded Front 25, Coinbase 25 and Uber 30, all Pass. Report that input procedure separately from the original rule behavior. [Baseline runner](evaluation/homework6.cjs) · [Offline OCR results](results/homework6-baseline/ocr-summary.json)
- **Evaluation and checkpoint.** The Excel importer keeps blank labels ungraded. Summaries distinguish correct absence, missed evidence, incorrect extraction, citation support, OCR findings, review burden proxies, API measurements and repeated-run consistency. The offline suite passed 107 tests. The audited private GitHub checkpoint `13ecb60` excluded raw outputs and private inputs. [Evaluation guide](evaluation/README.md) · [Experiment summary](evaluation/EXPERIMENT_SUMMARY.md)

## December 6 · V5 grouped evidence and phase 1

Aziz's December 5 V5 guide retained weights 25/15/20/25/15 and thresholds 80/60, capped current Series B at 3, and clarified that purely consumer marketplaces fall outside target sectors. Subsequent decisions replaced the eight standalone facts with five criterion-aligned evidence groups, removed the Advance cap for missing data, and retained mandatory Pass at Sector Fit 0 or 1. Missing information still affects evidence coverage and criterion scores. Actual transaction volume with growth can support Traction 5. Active users can contribute, while cumulative user count alone cannot justify a high score. The written V5 US target-market policy remains provisional pending clarification.

Aziz also approved reasonable inference from evidence inside the pitch deck. Each inferred conclusion needs explicit premises, source slides and a short rationale. This permits directly supported judgments when decks are terse and keeps them distinguishable from stated facts and missing information. An inference cannot become confirmed simply because its premise is grammatically well formed or its number OCR-corroborated.

Phase 1 added grouped extraction as a separate entry point and tested it offline. It retains source records and stable IDs, validates premise links and citations, and uses the previous application model settings. The running app, verification and verdict policies remain on their previous path. Pre-redesign checkpoint: local tag pre-v5-evidence-redesign at 13ecb60. Next work is the verification and merge adapter, then scoring, UI and evaluation migration. [V5 migration plan](V5_MIGRATION_PLAN.md) · [Schema](src/grouped_evidence.py) · [Tests](tests/test_grouped_extraction.py)

## December 6 · V5 Phase 2 verification and merge

The grouped adapter runs the existing 144 DPI OCR engine on each numerical item's own cited slides and keys findings by evidence ID. Contradictions and inconsistent numerical metadata withhold the affected item and its dependent inferences. Independently eligible evidence in that group is retained. Ambiguous or unavailable OCR stays visible for review. The optional verifier can assess whether premises are supported and whether the conclusion follows as two separate judgments. It is off by default and an advisory failure preserves local findings. An unassessed inference with structurally valid premises remains provisional.

The grouped form and merge API keep original values and source records. Matching form and deck evidence retain provenance, differences in a slot are flagged conservatively, and explicit choices record which source item was selected. Bulk acceptance skips conflicts and inferences. Inferences never displace explicit or form values in the same slot. Confirmations are scoped to the deck item and form value, so a new extraction does not silently inherit approval. If a form conflict withholds a premise, the dependent inference is excluded from the merged evidence too.

Eleven Phase 2 tests and all 135 project tests passed offline. Fixtures cover local contradictions, independence, premise dependencies, sign/currency/unit/period/forecast metadata, optional advisory failure and semantic rejection, conflict resolution, confirmation and re-extraction identity. The legacy screen remains on V3. Next phase needs an approved scoring policy for partially corroborated evidence, cumulative-only users and configurable Market Focus. [Grouped verification](src/grouped_verification.py) · [Grouped merge](src/grouped_merge.py) · [Offline tests](tests/test_grouped_verification_merge.py)

## December 6 · V5 Phase 3 scoring and decisions

The V5 scorer builds a text-only projection of eligible items from each criterion group. Every proposed score must cite eligible IDs in its own group. Source references and slide numbers are resolved locally, and any reliance on inference is labeled in the rationale. A missing criterion receives zero and remains visible. A contradicted or withheld item, a dependent inference, and a forecast excluded from actual traction cannot appear as inputs to the scoring request. The application-form target market takes precedence over conflicting deck market context.

Confirmed policies keep weights 25/15/20/25/15 and the 80/60 thresholds. The decision engine retains mandatory Pass for Sector Fit 0–1 and removes the V5 missing-information cap. Series B stays at or below 3. Traction can use actual revenue, volume or GMV with growth and can recognize justified active-user evidence in business-model context. Volume and GMV remain distinct from revenue. Provisional settings are the configurable cumulative-user-only ceiling of 1 and the Market Focus anchors, including 4 for a global target without explicit US inclusion.

Twenty-two new offline tests passed, and the full suite passed 157. A synthetic 85/100 case with missing market evidence advanced under V5 and remained capped in V3. A separate 80/100 case with Sector Fit 1 still passed on the investment opportunity. Mock scoring fixtures exercise high Traction anchors and market distinctions. They do not measure model scoring accuracy. The running app still uses V3. Mixed or ambiguous free-text context and the application of semantic anchors need calibration during tuning. No live calls, prior-run rewrites or configuration freeze occurred. [V5 rubric](config/investment_criteria_v5.toml) · [V5 scorer](src/grouped_scoring.py) · [Tests](tests/test_grouped_scoring.py)

## December 6 · V5 Phase 4 local integration

V5 is available as an explicit Streamlit mode. The launch default stays on V3 and previous saved results remain readable through their original path. V5 uses independent extraction and screening actions to preserve local control of inference. The application accepts deck-only, form-only and either ordering of both sources, with item-scoped confirmations and conflicts. Versioned local results carry the original extraction, merged provenance, score/decision, and API measurements. A V5 JSON result can be replayed without inference. OCR corroboration is displayed as a source match with review details.

Grouped evidence maps back to eight original fact bundles for evaluation. Reviewers continue to grade the entire original categories, while separate evidence-item and inference-premise/reasoning labels add coverage rather than changing the targets. V3 metrics and the original Homework 6 baseline remain available. Future V5 batch runs retain the existing provider pin, three independent repeats, and held-out gate. The prompt-injection procedure remains separate.

All 166 tests passed offline, including four workflows through the real pipeline with mocked model calls and OCR pages, a Streamlit form test, confirmation and saved replay, and a mocked V5 evaluation runner. No live V5 experiment or freeze occurred. Pending work is real-deck tuning and human grading, confirming the provisional Market Focus and cumulative-user policies, and approving freeze and the evaluation protocol. [V5 pipeline](src/v5_pipeline.py) · [UI](v5_ui.py) · [Evaluation guide](evaluation/README.md)

## Human–AI collaboration and future entries

Sijie reviewed the outputs and set approval boundaries, including preserving V1, changing controlled variables deliberately, replaying failures offline, and separating tuning from held-out evaluation. Aziz supplied domain judgment and owns independent grading. Codex assisted with implementation, experiments, tests and documentation. A human makes the final investment decision.

- **V5 rubric.** Record approved differences from the December 2 guide, rationale, example cases, regression tests, and whether comparisons use offline replay or fresh inference.
- **Tuning.** Record configuration, denominator coverage, runtime, costs, reviewer interventions and caveats. Collect independent human labels before revealing model output. Measure reviewer time directly before reporting a time saving.
- **Freeze.** Record the exact approved workflow, rubric, prompts, model/provider, DPI, baseline preprocessing, aggregation rules and test split. No freeze was present in the reviewed records.
- **Held-out evaluation.** After explicit freeze, record three independent runs per deck, failed runs, human agreement and consistency. The proposal targets 36/40 correct facts, 20/25 criterion scores within one point, 4/5 verdict matches, and zero unsupported claims among audited outputs. These are targets. Held-out results are absent from the reviewed records.

Append dated entries with the decision, why it was made, evidence type, artifact or commit, and unresolved questions. Keep original results intact and record corrections as separate entries.

Drafted with assistance from Codex (OpenAI), based on Sijie Ma's direction.
