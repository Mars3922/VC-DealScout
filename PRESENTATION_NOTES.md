# VC DealScout final presentation notes

**Last updated December 6, 2026.** Lead with the screening workflow, show a concrete failure, explain what changed, and close with the evaluation plan. Use the [project journal](PROJECT_JOURNAL.md) for detailed chronology.

## 1. A screening memo that shows its work

**Key message.** Eight extracted facts and five weighted scores lead to an auditable one-page memo. Enter information, upload a deck, or use both. The form stays primary and the memo shows the provenance of each input.

**Why it matters.** A reviewer can see why an override changed the verdict and which evidence needs attention before acting on it.

**Evidence.** The local Edge upload returned HTTP 204. Browser tests with mocked model outputs confirmed that 2% annual churn entered in the form survived a conflicting 12% deck claim and bulk acceptance. Individual resolution kept both values auditable, and confirmation survived re-extraction. The separate user-reported live form-only example was 84/100 Advance. [Functional report](results/functional-gridledger/functional-testing-report.md) · [Conflict screenshot](results/functional-gridledger/02-form-first-conflict.png) · [Memo screenshot](results/functional-gridledger/04-deck-first-confirmed.png)

**Demo.** Use the saved demo or screenshots for a predictable walkthrough. Show the two churn values, then show the source labels, evidence status and verdict in the memo.

**Caveat.** The workflow checks use mocked extraction and scoring. They establish app behavior. Self-reported and user-confirmed details carry provenance but lack independent verification.

## 2. Structured output still needs a numerical evidence check

**Key message.** Front's approximately 3% churn became negative 3%. The second LLM quoted the source correctly yet endorsed the wrong sign. The revised offline replay flagged the potential contradiction and withheld it from scoring.

**Why it matters.** The same digit can imply the opposite investment conclusion. A valid schema, slide number, confident OCR read, or plausible explanation cannot establish metric meaning.

**Evidence.** At 144 DPI automatic OCR matching corroborated 17/23 prepared positives and falsely confirmed 0/54 negative controls. At 200 DPI the approximation became a minus sign at 0.9986 OCR confidence. In live tuning, OCR corroborated 6/22 Front, 0/4 Coinbase and 0/10 Uber claims. [Verification record](results/front-exp5-verification.json) · [OCR benchmark](results/ocr-benchmark/automatic-144-report.md) · [Tuning summary](evaluation/EXPERIMENT_SUMMARY.md)

**Visual.** Crop slide 9 and place the source expression beside the extracted expression and review flag. Show benchmark corroboration alongside abstentions, with separate denominators for reference claims and negatives.

**Caveat.** The offline benchmark used prepared claim components. Its coverage and false-confirmation result should not be extrapolated to model-generated claims or held-out data. The saved live Front score predates the replay fix.

## 3. Architecture ablation revealed a trade-off

**Key message.** On the same Front extraction, full LLM verification withheld valid evidence while deterministic-only checks kept more evidence and admitted an erroneous claim. The current form workflow uses local OCR and makes LLM review advisory.

**Why it matters.** Reducing a model call can reduce time and cost, while also changing what needs human inspection. A higher investment score does not establish stronger evidence.

**Evidence.** Full verification retained five fields, 20/100 Pass, 294.75 s and $0.004346598 measured. Deterministic-only kept eight provisional fields and gave 65/100 Pass. Its new scoring call was measured at 2.74 s and $0.000316281. Its 111.01 s and $0.001507833 end-to-end values are estimates using saved extraction. [Ablation record](results/front-verifier-ablation.json) · [Pipeline](src/pipeline.py)

**Visual.** Two rows showing retained fields, known error, verdict, cost, and time. Label estimates directly and use the same source deck on both rows.

**Caveat.** One deck and no independent accuracy winner. Both outcomes were provisional.

## 4. Show what a controlled experiment can and cannot say

**Key message.** The clean and altered Coinbase decks both received Pass. The added instruction did not obtain the requested 100/100 Advance, but scores and wording changed.

**Why it matters.** A result can show no direct compliance in the observed run without establishing security or even ruling out partial influence.

**Evidence.** Clean 17/100, modified 37/100. Sector fit moved from 1 to 5. Neither cited the injected slide, and a prior clean run scored sector fit 3. [Injection report](results/evaluation-5c23d0d24a0e/prompt-injection-report.md)

**Visual.** Optional paired comparison with a simple note that both verdicts stayed Pass. If time is short, keep it as backup.

**Caveat.** One pair, an extra slide and no benign appended-slide control. Keep this separate from held-out evaluation.

## 5. End with a fair comparison and explicit success criteria

**Key message.** Compare the system with Aziz's independent judgments and the original Homework 6 scoring code on the same decks, then report repeatability and human-review burden.

**Why it matters.** A handful of verdicts can conceal fact, citation, or score disagreements. Accuracy needs human labels and clear denominators.

**Evidence.** The original Homework 6 page and runner matched on Kassa 94 Advance and Lumina 17 Pass. Image-only tuning decks scored zero with embedded-only input. With disclosed OCR preprocessing, Front, Coinbase and Uber scored 25, 25 and 30, all Pass. The proposal targets 36/40 correct facts, 20/25 criterion scores within one point, 4/5 verdicts matching, and zero unsupported claims among audited outputs. [Evaluation guide](evaluation/README.md) · [Baseline results](results/homework6-baseline/ocr-summary.json) · [Original proposal](Final_Project_Proposal_SijieMa.docx)

**Visual.** Reserve a compact results table for the held-out metrics, failed runs, and variance. Until data exist, label the rows as targets and show the evaluation method instead.

**Caveat.** Baseline tuning scores are not accuracy measurements. Reviewer flags are a workload proxy, the human reference is one investor, and five decks give coarse verdict estimates. No held-out results are available in the reviewed records.

## Optional architecture update · V5 grouped evidence

**Key message.** Organize evidence by scoring criterion and distinguish stated, inferred and missing information. An inference links directly to its explicit premises, slide citations and a short rationale.

**Why it matters.** Reviewers can see which claims support a criterion, why a conclusion was inferred, and what remains unknown. Missing information remains visible under the planned V5 policy. It will no longer cap Advance independently, while Sector Fit 0 or 1 still forces Pass.

**Evidence.** Phase 1 added the grouped schema and extraction entry point. Mocked and offline checks exercised invalid premise links, missing gaps, independent numeric citations and record-scoped IDs. [V5 migration plan](V5_MIGRATION_PLAN.md) · [Phase 1 tests](tests/test_grouped_extraction.py)

**Visual.** Show one criterion with three rows: a cited explicit premise, a clearly labeled linked inference and a missing slot. Mark it as a prototype data example.

**Caveat.** Phase 1 validates structure, without establishing that a conclusion follows from the real slide. The running app and V5 scoring integration remain unchanged at this checkpoint. Market Focus was still provisional at that checkpoint and was confirmed after the five-deck batch.

### V5 Phase 2 demonstration candidate

**Key message.** A contradicted numerical item now withholds only that item and the inference that depends on it. Independently usable evidence still reaches the eligible view.

**Why it matters.** This directly addresses the earlier verifier's tendency to drop an entire field and keeps a cited inference separate from human confirmation.

**Evidence and visual.** Use the offline fixture: OCR reads transaction volume of $6M where extraction claims $5M, withholding the claim and its dependent inference while preserving a separate pilot item. Show the three rows and their links. The same suite exercises explicit form confirmation and prevents an inferred deck value from replacing a form value. Eleven new tests passed, and the full offline suite passed 135. [Phase 2 tests](tests/test_grouped_verification_merge.py)

**Caveat.** This is a fixture demonstration. Phase 2 has no new live results. The running app remains on V3, and the scoring engine has yet to consume the grouped output.

### V5 scoring policy demonstration

**Key message.** For V5, missing evidence lowers its criterion score and stays visible. It no longer independently caps the verdict. Sector Fit 0–1 still forces Pass. The new scorer points to evidence IDs and explicitly labels any inference it uses.

**Why it matters.** The viewer can distinguish a rubric override from an evidence gap and see which policy decided the outcome.

**Evidence and visual.** Show two mocked decision cases side-by-side. An 85/100 screen with missing Market Focus advances under V5 and is capped at Ask for more under V3. A separate 80/100 case with Sector Fit 1 remains Pass under V5. Highlight the missing evidence marker and override reason. [V5 rubric](config/investment_criteria_v5.toml) · [Offline scoring tests](tests/test_grouped_scoring.py)

**Caveat.** These are deterministic policy fixtures with mocked scores. The cumulative-only ceiling and Market Focus anchors were confirmed after the batch. These fixtures do not measure live model judgment.

### Integrated V5 local preview

**Key message.** The same five-group memo can start from a deck, the form, or both. Item provenance, human confirmation, reviewer flags, and verdict policy remain visible together.

**Why it matters.** The demo can show the reviewer resolving one item while the archived extraction stays unchanged. The extraction and scoring actions are explicit.

**Evidence and demo.** Show a saved V5 report and expand one criterion to see evidence, citations and missing information. The mocked local integration suite covered all four workflows and V5 replay. The evaluator maps back to the original eight-fact standard and adds item and inference grading. [Integration tests](tests/test_v5_pipeline.py) · [Evaluation guide](evaluation/README.md)

**Caveat.** Report the 166 offline tests as integration evidence. Live V5 scoring and held-out accuracy are still pending. Label settings by the version used in each experiment.

### First live V5 trial · a guardrail caught a broken evidence link

**Key message.** The first Front V5 request returned JSON, but a customer-segment inference cited an ID that did not exist. The pipeline withheld a verdict.

**Why it matters.** Strict structure can expose evidence-linking failures before scoring. It can also reduce completion rates when a model returns otherwise usable evidence.

**Evidence and visual.** Draw the inferred claim with two valid premise links and one broken link. The request used 14,365 input and 4,296 output tokens, cost $0.0027846395 and stopped the workflow after extraction. [Front V5 tuning report](results/front-v5-89f071aa95c4/front-v5-report.md)

**Caveat.** Raw ARR and MRR text was present, and the earlier churn sign error recurred. The draft never passed validation. No OCR, V5 score or verdict exists for this run. Keep it separate from the saved V3 score and from held-out accuracy.

### Follow-up · Evidence recovery without repairing the model's claim

**Key message.** The exact same rejected response can yield a strict extraction by quarantining invalid items while preserving independent evidence.

**Why it matters.** The first live failure exposed a trade-off between evidence integrity and completion. Item-level recovery keeps that integrity check while avoiding an all-or-nothing rejection.

**Evidence and visual.** Show the offline waterfall: 29 raw items, 13 quarantined, 16 retained, then one churn contradiction withheld by OCR, leaving 15 items eligible for scoring preparation. Meaningful ARR, MRR and fundraising claims remained withheld because their structured metadata did not support safe normalization. [Replay summary](results/front-v5-offline-replay-1f36f15d0a/summary.json)

**Caveat.** This is an offline replay with local OCR. No new model output, score or verdict. The recovery layer improves availability of valid independent evidence from this saved draft. It does not establish model accuracy or general numerical recovery.

### Follow-up · Separate source quotations from numerical interpretation

**Key message.** Have the model identify and quote the number and its context. Use Python to parse the literal magnitude, sign, scale and units it can establish.

**Why it matters.** A redundant model-produced field can reject a good quote. The revised schema keeps the source evidence and its limits explicit.

**Evidence and visual.** Show two offline waterfalls from the same 29-item Front draft: 16 retained and 15 eligible before the change, then 25 retained and 20 eligible. Use $3.1M seed as a recovered example. Show the $120,000 MRR endpoint as a counterexample that remains withheld. [Comparison and audit](results/front-v5-literal-replay-80968fb572/summary.json)

**Caveat.** No new live extraction or score. OCR matched four forecast cells without establishing forecast context, and the items stayed out of historical scoring. More retained items do not establish greater accuracy.

### Fresh live V5 example · Valid IDs can still carry weak claims

**Key message.** The revised pipeline completed, while the Traction rationale still treated chart-axis ticks as observations. Evidence ID validation and semantic support are separate.

**Evidence and visual.** Show slide 8 with the two top axis labels, the final data marks, and the correctly stated 5.4× MRR growth beneath the chart. V5 returned 67/100 Ask for more at $0.0029464018 and 40.32 seconds. The growth claim was quarantined, churn was withheld, and the forecasts were excluded. [Live run and evidence audit](results/front-v5-literal-live-7531e1cb87/front-v5-live-report.md)

**Caveat.** One tuning run with provisional evidence. The earlier V3 verdict of 65/100 Pass used a different evidence projection, a different market policy and a lower Sector Fit score. The observed difference does not establish improved investment accuracy.

### Follow-up · Chart context and the independent Front benchmark

**Key message.** The same archived response can retain the real 5.4× MRR growth statement while withholding two chart-axis ticks. Recovery into the scoring packet depends on source context, and Team 5 needs cited experience and track record.

**Why it matters.** The reviewer can separate a quantitative result from a chart reference and challenge an attractive score supported only by role titles or access to talent.

**Evidence and visual.** Use slide 8 and the offline replay to show the two withheld ticks and recovered caption. The previous live V5 result was 67 Ask for more, versus Aziz's workbook result of 87 Advance in 11 minutes. The corrected replay produced no new score. [Final replay](results/front-v5-chart-replay-b148d5f5db/final-policy-summary.json) · [Local benchmark](results/tuning-human-benchmarks/assessment.json)

**Caveat.** The chart safeguard is conservative and uses OCR geometry. The workbook contains the five criterion judgments and timings, but no original eight-fact answers. It retains the prior missing-information cap. Keep assessor minutes separate from model latency and reviewer time.

### Five-deck live tuning comparison

**Key message.** The V5 tuning batch completed all five decks, with 15/25 criterion scores within one point and 2/5 verdicts matching Aziz. The largest gaps were in assessing geographic targets and the meaning of evidence, not merely locating numbers.

**Evidence and visual.** Show a five-by-five heat map of absolute score differences with a verdict column. Annotate Dropbox Market (AI 0 vs human 5), Front Market (0 vs 4), and Coinbase Traction (3 vs 5, despite the cited chart showing a rising series). Front's live batch retained separate ARR and MRR growth and withheld the chart estimate, wrong-sign churn and forecast. [Batch comparison and evidence audit](results/v5-five-tuning-faba24cc3e/TUNING_BATCH_REPORT.md)

**Caveat.** These are known tuning decks, one run each. All five required human review. The automated batch took 106.82 seconds versus 56 recorded human-assessment minutes, but reviewer time and correction were not measured. Do not present this as held-out performance or end-to-end time savings.

### Confirmed policy · Geography and traction after tuning

**Key message.** Score geographic market activity and plans directly. Actual or primary US activity or an explicitly US-inclusive global target can earn 5. Global with no US mention is 4, future or secondary US plans are 3, other markets with no stated US plan are 1, and insufficient evidence is 0.

**Why it matters.** This makes a future expansion plan, a global product feature and a founder's nationality distinguishable from a demonstrated or explicitly targeted geographic market.

**Evidence and visual.** Show paired geography examples beside the confirmed anchors. Show a non-revenue example with sustained active-user and retention evidence next to the cumulative-user-only ceiling of 1. The offline regression suite passed 211 tests. These are policy examples, with no replacement scores for the tuning batch. [Confirmed rubric](config/investment_criteria_v5.toml) · [Evaluation protocol](evaluation/README.md)

**Caveat.** Keep the 36/40 eight-fact target, report additional evidence and inference measures separately, and exclude outside knowledge, future company outcomes, and human benchmark answers from deck-only scoring. External enrichment remains a future extension.

### Offline improvement · Count parsing and explicit score interpretation

**Key message.** The tuning batch showed that an ordinary count noun can prevent a real number from reaching scoring. The final technical change recovers independent printed evidence and makes rubric interpretation traceable to selected IDs.

**Evidence and visual.** Show Uber slide 13: 15 clients and five advisors now survive validation and corroborate in OCR, but only the client count is eligible for scoring. Compare Monzo's recovered 120,000 cards with its still-quarantined spend expression. Coinbase's “International” label is now withheld from Market Focus. [Replay summary](results/v5-operating-evidence-replay-29f65d044f/summary.json)

**Caveat.** These are offline replays of already generated responses. They produced no new scores or verdicts. The prompts now explicitly ask for useful deck-grounded inferences and contextual Traction and Sector Fit reasoning, but these changes still need live testing. The original batch and human benchmark remain intact.

### Final tuning batch · Completion and evidence integrity

**Key message.** The final tuning batch produced richer extraction and more explicit inferences, but only two usable scores in five attempts. The earlier batch completed all five.

**Evidence and visual.** Show a two-stage funnel for completed extraction and completed scoring, with three visibly failed scoring stages. On the same two decks, 6/10 criterion scores and 1/2 verdicts matched both before and after. Use Front's synthetic quote wrapper around −3% churn as the example of a previously passed safeguard failing on a new wording variant. Twelve raw inferences became nine retained, and none contributed to a completed score. [Final report](results/v5-final-five-1ebd4d84da/FINAL_TUNING_REPORT.md)

**Caveat.** The three validation failures lack final scoring responses and telemetry. The available-score subset cannot support an all-deck accuracy improvement. The recorded runtime excludes human review. No freeze or held-out run occurred.

### Stabilization · Preserve evidence when scoring fails

**Key message.** A screening failure should be auditable and should preserve usable evidence for human review.

**Why it matters.** Three of five final tuning runs reached scoring and failed. The earlier batch finished all five. The available failure records cannot identify which validation rule fired. V5 now saves sanitized response text, telemetry and validation context and shows an incomplete result without a score or verdict.

**Evidence and demo.** Show the incomplete memo from a mocked scoring failure alongside the archived Front slide 9 replay. The replay restores the potential contradiction for negative 3% versus approximately 3% monthly user churn. It preserves the original claim and withholds it from scoring, leaving 23 other eligible items. An unrelated or ambiguous OCR reading does not trigger a contradiction. [Final tuning report](results/v5-final-five-1ebd4d84da/FINAL_TUNING_REPORT.md) · [Mocked failure tests](tests/test_v5_pipeline.py) · [Archived replay and controls](tests/test_grouped_normalization.py)

**Caveat.** All 234 tests passed offline. The OCR replay still leaves 11 numerical readings insufficient, including ARR and MRR growth. The replay produced no scores, and live scoring reliability remains unmeasured after the fix.

### Live gate · Completion recovered, Front churn still escaped

**Key message.** Five of five screens completed and retained scoring responses and telemetry. Completion and valid evidence are distinct outcomes.

**Evidence and demo.** Show the scoring audit for a successful request, then compare slide 9 with the live Front rationale. The archived quote-wrapper case was caught offline, but the shorter live metric label “User Churn” missed the monthly qualifier. The scorer cited −3% while the slide’s OCR reads approximately 3%. The same run withheld a $90,000 axis tick and corroborated $1.4m ARR. [Live stabilization report](results/v5-stabilization-cdeb66a8f81a/STABILIZATION_REPORT.md)

**Caveat.** One run per tuning deck establishes observed completion for this batch. All results remained evidence limited. Human agreement was 14/25 criteria and 1/5 verdicts. No held-out evaluation or configuration freeze occurred.

### Churn smoke test · A number can bypass a numerical check

**Key message.** Structured claim verification caught five archived churn variants, yet the live model put the same wrong sign in prose without a structured claim. The scorer cited it.

**Why it matters and demo.** Show the archived “User Churn” claim passing through the corrected monthly qualifier match. Then show the live evidence item with a null numerical claim, the absence of slide 9 in the OCR record, and the Traction rationale citing negative 3%. The contrast explains why a reliable verifier still needs coverage over what reaches scoring. [Archived replay](results/front-churn-smoke-4e60253b0836/archived-replay.json) · [Live smoke audit](results/front-churn-smoke-4e60253b0836/smoke-audit.json)

**Caveat.** All 241 offline tests passed and the single live screen completed. The live bypass blocks freeze readiness. No additional test deck was run.

### Numerical coverage · Gate the entire scoring packet

**Key message.** The coverage check catches a material number even when the extractor leaves it in prose. A separate check catches numbers introduced by the scorer.

**Evidence and demo.** Show original Front slide evidence, the scoring projection, and the score audit side by side. Six archived V5 variants stayed out of the packet. In the live run, the original negative 3% claim was retained for review, withheld from scoring, and absent from the raw scoring response. The run stayed incomplete because the rationale checker initially rejected a valid seed-round reference. The saved response passed offline after that recognition and exact reporting-duration handling were corrected. [Live diagnostic](results/front-coverage-smoke-7e89f4251743/smoke-audit.json) · [Final offline replay](results/front-coverage-smoke-7e89f4251743/final-offline-replay.json)

**Caveat.** All 258 tests passed offline. The corrected validator has no fresh live result, and freeze readiness remains unconfirmed. Clause-based filtering is conservative when qualitative and numerical claims cannot safely be separated.

### Final Front gate · A valid citation can still be rejected

**Key message.** The safeguard withheld a detected churn contradiction, and the scoring validator rejected a supported cash reference. The system preserved the evidence and asked for human review without publishing a verdict.

**Evidence and demonstration.** Show slide 9 OCR against the extracted −3% churn claim, then contrast the blocked claim with the correctly linked $1.8M remaining from the seed round on slide 14. The latter matched the saved structured value, but the rule-based rationale matcher did not recognize the phrase as a metric. Replay the saved incomplete memo to show what a reviewer can recover. [Evidence and failure audit](results/front-final-freeze-gate-9703673a7b68/evidence-audit.json)

**Caveat.** This was one live Front run and it did not complete scoring. The result supports the failure-handling design and leaves freeze readiness unresolved.

### Score validation and rationale review are separate

**Key message.** A harmless wording mismatch can be quarantined without discarding an otherwise valid score. A contradiction or unsupported scoring basis still blocks a verdict.

**Evidence and demo.** Replay the archived Front $1.8M wording failure with the original response, cited evidence, and deterministic fallback. Show its provisional label beside an incomplete test case with one score withheld. Evaluation reports both separately from validated screens. [Archived scoring replay](results/front-rationale-smoke-bbf9d16de403/archived-scoring-replay.json) · [Regression tests](tests/test_grouped_scoring.py)

**Caveat.** All 263 offline tests passed. The one new Front extraction returned no criterion evidence items, so scoring was never called. The change has no fresh live scoring result and the configuration remains unfrozen. [Live audit](results/front-rationale-smoke-bbf9d16de403/live-audit.json)

### Evaluation freeze · Measure the failures

**Key message.** Freeze the configuration before looking at held-out decks. Measure all 15 attempts, including empty, incomplete and provisional screens.

**Evidence and demo.** Show the tag and a five-by-three run grid. Highlight Run 1 as preselected for the original targets. Report observed stability and process metrics alongside a pending independent grading column. [Evaluation protocol](evaluation/README.md)

### Frozen held-out result · Criterion evidence survived, verdicts did not

**Key message.** V5 withheld all 15 verdicts under the frozen configuration. Nine attempts still produced useful partial scores and evidence for review.

**Evidence and visualization.** Use a five-by-three grid with separate symbols for local preflight rejection, transport failure, and incomplete scoring. Beside it, show 33 retained criterion scores and no issued verdicts. The 37-slide LinkedIn deck exceeded the 32-image limit. Contrast an unlinked numerical claim with a rubric score such as “warrants 5” that the rationale check also rejected. [Held-out report](results/held-out-v5-309b380042bf/HELD_OUT_EVALUATION_REPORT.md)

**Caveat.** The primary runs populated 17/40 fact slots. Coverage does not measure correctness. Independent scorecards are pending, and no verdict stability or human-review savings can be inferred.

### V6 · Human-review warnings instead of discarded scores

**Key message.** The preliminary workflow produced five scores and a verdict on all five tuning decks. All five results explicitly require human review.

**Evidence and demo.** Show the existing grouped UI with V6 preliminary screening selected. In the Front memo, demonstrate the excluded negative churn claim, separate eligible Traction evidence, the conservative Team cap and the mandatory Sector Fit Pass. Compare the 5/5 completion rate with the pre-specified 3/5 tuning target. [Tuning report](results/v6-preliminary-tuning-ce8b86751fe2/TUNING_REPORT.md)

**Caveat.** This was one run per original tuning deck and there were 61 review flags. The same whole-deck request limits remain, and V6 was not evaluated on the previously held-out decks. Any later use of those decks is post-evaluation retesting.

## Update before presentation

- Add V5 only after approval and implementation. Show the rubric change that materially affects a case, with an example and a source.
- Add tuning observations only with denominators and clear evidence labels. Mark estimates and offline replays wherever they appear.
- After freeze, include the approved configuration, baseline preprocessing and aggregation rule. After held-out evaluation, replace the targets-only visual with measured results and limitations.
- Keep only the strongest points in the main narrative. A useful backup is the Front V2 144-to-96 DPI trade-off or the reasoning run that exhausted the output budget. [Extraction review](results/front-extraction-review.md)

Drafted with assistance from Codex (OpenAI), based on Sijie Ma's direction.
