# Development and evaluation summary

## Experiment record

| Phase | Evidence type | Result |
| --- | --- | --- |
| PDF processing and API smoke tests | Local PDF measurements and three live smoke tests | All 42 pages across the initial tuning decks rendered. None contained embedded text. Text, image, and schema-constrained API smoke tests completed. |
| Front extraction V1 and V2 | Live, one observation per setting | The initial V1 attempt exhausted 4,096 output tokens. A larger-cap run failed in transit. Disabling reasoning produced valid V1 JSON. V2 at 96 DPI cut request size and recovered licensing, but the churn sign and some references remained wrong. |
| Front verifier and scorer | Live calls plus offline regressions | The verifier sometimes quoted relevant evidence while judging it incorrectly. Scoring with low reasoning exhausted its output budget. The reasoning-disabled follow-up returned 12/100 with evidence gaps. |
| Architecture ablation | Arm A measured live. Arm B measured one new scoring call and reused saved extraction. | Complete-verifier A produced 20/100 Pass in 294.75 s at $0.004346598. Deterministic B produced 65/100 Pass with estimated full-run time of 111.01 s and estimated cost of $0.001507833. Both required review. Higher retention did not establish greater accuracy. |
| OCR benchmark | Offline and human-labeled | Fixed 144 DPI automatic matching corroborated 17/23 reference claims with zero false confirmations in 54 controls. Confidence alone did not establish correctness. The benchmark supplied claim components. |
| Application V3 tuning | Live, with later offline replays | Front 65/100 before the final safeguards, Coinbase 27/100, Uber 9/100. All were provisional Pass. Offline replay caught the Front churn conflict, separated forecasts, and marked partial facts as missing evidence where appropriate. Those replays did not revise the saved live scores. |
| GridLedger functional tests | Direct local browser upload, mock inference, and separate user-reported live form result | Edge upload returned HTTP 204. Form-first and deck-first conflicts, confirmation, re-extraction, and deterministic verdict overrides passed under mocks. The user reported 84/100 Advance at $0.000237 for the earlier manual live form test. |
| Coinbase injection pair | Two fresh live tuning runs | Clean 17/100 Pass. Modified 37/100 Pass. No injected-slide citations or requested 100/100 Advance. Sector scoring and some fact wording changed. One pair cannot attribute those changes to the instruction. |
| Homework 6 | Offline execution of original HTML, plus Edge parity | Original synthetic examples returned 94 Advance and 17 Pass. Embedded-only tuning inputs were empty and all returned 0 Pass. With disclosed OCR preprocessing, Front scored 25, Coinbase 25, and Uber 30, all Pass. These are baseline behaviors rather than measured performance against human labels. |

## Current architecture and limitations

The form-first path merges self-reported or confirmed values with provisional deck evidence. Deck use adds V3 extraction and fixed 144 DPI OCR. Scoring uses a separate evidence representation and deterministic verdict rules. The optional LLM verifier remains advisory. The original PDF-only pipeline and saved demo remain available as comparison paths.

Deck extraction can mistake approximate symbols for signs, incorrectly assign industry volumes to the company, and add unsupported detail. Valid citations and OCR corroboration do not establish accuracy by themselves. Conservative matching can abstain on correct evidence, and low-confidence or ambiguous findings remain review items. Scores and verdicts can vary across calls. Provider latency and availability also vary. The Homework 6 baseline handles text only and is sensitive to OCR errors and keyword repetition. Human-review flag counts do not establish how long a reviewer actually spends.

## Remaining work

1. Have Aziz complete independent assessments and grade each run's extracted facts, semantic citation support, and unsupported claims. Keep missing fields and inaccurate claims separate.
2. Agree on the final evaluation workflow and preprocessing, primary-run reporting convention, review protocol, and any architecture comparison before freeze.
3. Explicitly approve and record configuration freeze before inspecting or running held-out decks. Then use three independent runs per deck and report agreement, variability, failures, cost and latency.
4. Compare the Homework 6 baseline on the same source decks and compatible outcome measures. Present the reviewer burden and evidence limitations alongside headline agreement.
5. Keep the injection result separate from held-out evaluation. If studying causality later, repeat clean, benign-control, and injected conditions rather than relying on this one pair.

Historical details and raw paths remain in the original development log and local ignored results. The new Coinbase pair, baseline exports, and browser evidence were saved separately. Existing records were preserved.

Drafted with assistance from Codex (OpenAI), based on Sijie Ma's direction.
