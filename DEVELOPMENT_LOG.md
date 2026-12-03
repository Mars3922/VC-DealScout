# VC DealScout Development Log

## December 2, 2026 · MVP checkpoint

The local MVP can take one PDF through extraction, verification, scoring, and a deterministic decision, then display the result in Streamlit. The demo defaults to a saved Front result and can be inspected without a live API call. The production pipeline still includes the LLM verifier. The Python-only arm was an ablation experiment and did not change production behavior.

Standalone Python 3.12.10 and the project `.venv` were verified. The environment uses PyMuPDF 2.2, HTTPX 0.29.0, Pydantic 2.14.4, python-dotenv 1.2.4, Streamlit 1.68.0, and pytest 9.2.0. The dependencies in `requirements.txt` are not fully pinned. The OpenRouter client loaded the local credential without printing it. Three setup smoke tests passed for text, a single slide image, and strict multimodal JSON.

### PDF processing

At 144 DPI, PyMuPDF rendered all 42 pages across the initial three tuning decks. No pages yielded embedded text.

| Deck | Pages | Pixel dimensions at 144 DPI | Render time | PNGs retained | Peak Windows working set |
| --- | ---: | --- | ---: | ---: | ---: |
| Coinbase | 8 | 1920 × 1080 | 0.365 s | 3.19 MiB | 126.18 MiB |
| Front | 21 | 2048 × 1152 | 1.469 s | 12.33 MiB | 127.25 MiB |
| Uber | 13 | 1440 × 900 | 0.542 s | 3.83 MiB | 136.20 MiB |

### Extraction on Front

All runs used whole-deck multimodal requests with the same eight-field schema and no retries. The successful runs used Wafer. The first two did not retain provider metadata. Reasoning tokens count toward the output budget.

| Run | Prompt and DPI | Reasoning / output cap | Request bytes | Input / output / reasoning tokens | API cost | API time | Outcome |
| --- | --- | --- | ---: | --- | ---: | ---: | --- |
| 1 | V1, 144 | Unset / 4,096 | 17,247,650 | 21,003 / 4,096 / unavailable | $0.003037233 | 114.10 s | Output limit. No usable JSON. |
| 2 | V1, 144 | Unset / 16,384 | 17,247,651 | Unavailable | Unavailable | 123.34 s | Communication failure. |
| 3 | V1, 144 | None / 16,384 | 17,247,681 | 20,977 / 972 / 0 | $0.001536387 | 216.95 s | Eight fields. |
| 4 | V2, 144 | None / 16,384 | 17,248,581 | 21,152 / 942 / 0 | $0.001530912 | 68.54 s | Eight fields, including an incorrectly missing business model. |
| 5 | V2, 96 | None / 16,384 | 8,708,853 | 14,432 / 861 / 0 | $0.001149312 | 24.58 s | Eight fields. Recovered licensing, misread churn, and omitted the projection citation. |

V1 captured detailed traction but included granular inbox categories and mixed the profitability estimate with historical performance. V2 focuses on decisions, labels forecasts, and calls out absent sub-details. Both V2 runs marked geography and allocation as missing. The 144 DPI run also called out missing financing terms and flagged funding numbers. The 96 DPI run found the licensing statement on slide 11, but read approximately 3% user churn as −3%, omitted slide 18 for projections, and missed the funding review flag. The lower-resolution V2 run used about half the request bytes and 25% less reported API cost than 144 DPI V2. Each condition was observed once.

### Evidence verification and scoring

- The first evidence-verification run reused Experiment 5 and sent 16 cited slides at 144 DPI. Wafer returned 16,613 input tokens, 2,134 output tokens, zero reasoning tokens, $0.001871583 reported cost, and 125.38 seconds API time.
- Deterministic checks restored the funding review flag. The verifier quoted slide 9's approximately 3% monthly user churn while still endorsing −3%. It also labeled the licence-sales claim unsupported while quoting supporting evidence on slide 11. The uncited forecasts stayed unsupported under cited-slide review.
- The revised verifier separates source quotations and structured numeric pairs from judgments. Offline regressions detect the churn mismatch if the pair accurately represents the original claim and quote. They detect contradictory support labels and keep those findings unresolved. The live pipeline showed a remaining failure mode when the model supplied the corrected churn value in both sides of the pair.
- On the saved Experiment 5 evidence, the first text-only scoring request used reasoning `low`. All 4,096 output tokens were reported as reasoning. It returned no scores at $0.002039877 and 24.08 seconds. The controlled `none` follow-up returned valid scores at 1,421 input tokens, 354 output tokens, zero reasoning tokens, $0.000242391, and 2.70 seconds.
- The controlled follow-up scored sector/stage/traction/team/market **0/0/3/0/0**. Slide 14's $1.4M ARR milestone supported the provisional traction score. Geography was missing, and sector, round, and team were unresolved. The result was **12/100 → Pass**, driven by evidence gaps and the sector override.

### Integrated run and architecture ablation

Fresh pipeline run `run-035dc8370832` extracted at 96 DPI, verified at 144 DPI, and scored text with reasoning disabled throughout. All three calls finished on Wafer. Extraction, verification, and scoring API times were 107.49, 183.45, and 1.86 seconds. Total reported cost was $0.004346598 and elapsed time was 294.75 seconds. The run recovered sector and team evidence. Contradictory or unresolved verification excluded the company description, traction, and round. Slide 18 was cited in the new extraction.

| Arm | Evidence retained | Sector / stage / traction / team / market | Weighted total | Threshold verdict → final verdict | Cost | Elapsed |
| --- | --- | --- | ---: | --- | ---: | ---: |
| A · Full verifier, saved run | Five fields eligible, three excluded | 1 / 0 / 0 / 3 / 0 | 20 | Pass → Pass | $0.004346598 measured | 294.75 s measured |
| B · Python-only checks, shared extraction | Eight provisional fields, none excluded | 1 / 5 / 5 / 5 / 0 | 65 | Ask for more → Pass | $0.001507833 estimated | 111.01 s estimated |

B made one measured scoring request using 1,859 input tokens, 523 output tokens, zero reasoning tokens, $0.000316281, and 2.74 seconds API latency. Python checks took 0.006 seconds. The B end-to-end estimates add those new measurements to the saved extraction and local processing. Both arms needed human review.

Manual inspection confirmed that A withheld valid growth and fundraising evidence, while B let the churn transcription error reach the scorer. B's team score of 5 asserted direct sector experience more strongly than slide 16 supports. Its stage rationale asserted a live product without citing the product evidence, and its traction citations included slides whose relevance to the score was unclear. Score differences reflect evidence retention and scoring judgment. There is no measured accuracy winner from one deck.

### Open issues and design decisions

- Choose the verification architecture after comparing claim-level precision, recall, and manual-review workload across tuning decks. The full verifier can reject correct claims or contradict its quotations. Python-only checks cannot validate image-only values or whether a citation supports the claim.
- Improve evidence linkage and judge calibration. Combined fields can lose valid subclaims. The conservative matcher can leave valid paraphrases and numeric pairs unresolved, and a model may rewrite the claim when preparing a pair. Matching a number in embedded text does not establish the metric, period, or meaning.
- Citation checks enforce slide ranges and eligible IDs. They do not independently verify semantic support for each clause in a scoring rationale. The scorer can overstate support for the highest team or stage anchor.
- Resolve how to communicate zeros caused by missing or unresolved evidence. Current rules can force Pass on a zero arising from an evidence gap. The UI keeps those scores provisional and labels completeness and human-review status separately. Consider alternate behavior only with rubric approval.
- Validate 96 versus 144 DPI on dense charts and small type across several decks. Small text and symbol errors persist. Image-only and chart-derived findings remain manual-review items. OCR and chunking are open options and are not implemented.
- OpenRouter latency and provider availability vary. Unset or low reasoning can exhaust the completion budget, and a previous attempt ended without a usable response. The provisional pipeline uses reasoning `none`, zero retries, and no provider fallback. The price and latency comparisons above reflect individual observations.
- Confirm regional and financing requirements, treatment of partial fields, and held-out aggregation before the freeze. Confirm the PDF library's licensing if the project will be publicly distributed. Maintain a separate copy of the local demo records because they are ignored by Git.

### Next session

1. **Tune across multiple decks.** Complete the planned five-deck tuning set with public or synthetic decks. Have Aziz supply independent fact and criterion labels. Compare architecture and DPI choices on the same inputs, recording exact numbers, citations, flag accuracy, usable evidence, cost, and latency.
2. **Select the verification architecture.** Compare omission and error rates, particularly for image-only evidence. Document the choice and the human-review policy.
3. **Freeze configuration.** Version the prompts, model and reasoning settings, DPI, evidence policy, rubric, verdict thresholds, and evaluation instructions before opening the held-out decks.
4. **Run held-out evaluation.** Use the five held-out decks, three runs per deck, and a separate deck with an embedded instruction. Compare with Aziz's judgments and the Homework 6 baseline. The proposal targets at least 36/40 correct facts, 20/25 scores within one point, 4/5 matching verdicts, and zero unsupported claims. Report agreement, run-to-run variation, token usage, and cost. Decide the aggregation rule before scoring.
5. **Prepare the presentation.** Demo a saved result, show one cited chart or verification gap, summarize measured accuracy and ablation tradeoffs, and describe the review boundary and next work.

### Local artifacts

The original `Final_Project_Proposal_SijieMa.docx`, Aziz's reference documents under `reference/`, and the tuning PDFs remain in place. The ignored `results/` directory contains `front-v1-runs.json`, `front-v2-exp4.json`, `front-v2-exp5.json`, `front-extraction-review.md`, `front-exp5-verification.json`, `front-scoring-experiments.json`, `front-verifier-ablation.json`, and the full `run-035dc8370832/` demo record. The checkpoint tracks source, prompts, tests, rubric, and documentation. It leaves credentials, PDFs, and generated results local.

Drafted with assistance from Codex (OpenAI), based on Sijie Ma's direction.
