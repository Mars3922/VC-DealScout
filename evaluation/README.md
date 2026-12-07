# DealScout evaluation tools

Run commands from the repository root with the project's Python 3.12 environment. Put decks, human answers, and generated outputs under the existing ignored directories. Keep the original proposal, scoring guide, and Homework 6 HTML separate from the harness. The production application is unchanged.

## Assessments and metrics

Use the supplied **DealScout Manual Assessment.xlsx**. The importer reads only explicitly mapped worksheets. It uses the eight existing fact rows, five criterion rows, and **Manual final verdict** in C27. Enter “not in deck” explicitly for absent information. Blank cells remain ungraded. Use comma-separated slide numbers or ranges. The guide remains the source for criterion anchors, weights and overrides. Record independent human answers before showing the evaluator model output.

Create a local sheet-map JSON such as `{"Front":"frontapp","Coinbase":"coinbase","Uber":"uber"}`. To judge semantic accuracy, compare each extracted claim with the independent human reading and cited slides. Supply an optional review file keyed by the run ID printed in the summary, such as `coinbase/run-1`:

```json
{
  "coinbase/run-1": {
    "facts": {"traction": "incorrect", "sector": "correct"},
    "claims": {"0": "unsupported", "1": "supported", "2": "uncertain"},
    "narrative_claims": {"business_model:monetization": "unsupported"},
    "citations": {"traction:3": "supported", "traction:7": "unsupported"}
  }
}
```

Fact grading keeps correctly missing facts, missed present facts, asserted absent facts, and wrong present facts separate. The eight-field accuracy denominator includes graded fields only. Presence is scored automatically when the human reference establishes absence, but present paraphrases need semantic review. Give only one citation label per audited citation instance. Reference-slide overlap and in-range citations are diagnostic counts. They do not establish that a slide supports a claim. Report audited claim counts alongside unsupported counts. An empty review produces no accuracy or unsupported-claim claim of zero errors.

OCR results count corroboration, potential contradictions, and abstentions independently of human labels. Review burden is reported as flagged numerical claims, flagged fields, flag counts, and runs requiring review. This is an operational proxy. Actual reviewer minutes require a timed human study. API totals show how many calls reported each metric. Missing costs and token counts stay unavailable. Per-deck consistency reports pairwise verdict agreement, three-run unanimity, total-score spread, and criterion ranges.

```powershell
.\.venv\Scripts\python.exe -B -m evaluation.metrics <trial.json> <trial.json> <trial.json> --workbook <xlsx> --sheet-map <map.json> --reviews <reviews.json> --output results/assessment-summary.json
```

Use the proposal's primary denominators of 40 facts, 25 criterion scores, and five verdicts for five held-out decks. Proposed reporting convention for approval before freeze is to use run 1 for those comparisons, report all three runs for stability, and show the repeat-run agreement rates separately. Targets are 36/40 correct facts, 20/25 criterion scores within one point, 4/5 verdict matches, and zero unsupported claims among the fully audited outputs. Do not claim a target was reached while relevant items remain ungraded.

## Future live batch

```powershell
.\.venv\Scripts\python.exe -B -m evaluation.run configuration
.\.venv\Scripts\python.exe -B -m evaluation.run batch --live --split tuning --decks coinbase.pdf
```

Each deck gets three fresh extraction and screening attempts in separate directories, with no retries or shared extraction. This runner evaluates the current application deck path with an empty form and optional LLM verifier off. Record it separately from the legacy PDF-only pipeline. A failed stage stops the batch and leaves a local trial record. Compare failure rates as well as completed runs. All examples are for tuning. Held-out mode additionally requires `--freeze-attestation` with an independently approved local JSON recording `approved: true`, `split: "held_out"`, the exact `decks` list, and `configuration` from the first command. The runner checks the attestation before looking up any deck files. No freeze or attestation was created here. It is a workflow guard and cannot establish authorization by itself.

## V5 grouped evaluation

Use `--workflow v5` on the existing runner's configuration, batch, or injection modes. V3 remains the default. The V5 path still pins the evaluation provider, uses the same image and reasoning settings, and leaves advisory verification off. Future V5 manifests hash the active rubric and prompt files. The held-out attestation must match the selected workflow and configuration. No V5 batch or injection run was sent live during integration.

The grader projects the **original deck extraction** into eight fact categories before any OCR exclusion, human correction, or form merge. A group cannot hide an erroneous item. The projected text explicitly labels inferred items. A reviewer evaluates the entire bundle, including missing subclaims, incorrect assertions, and reliance on inferences, against the original eight-fact standard. An inferred claim does not receive credit by default, and an inference asserted for a category human-labeled absent still counts as asserted when absent. The resolver adds no synthetic facts.

| Original category | V5 projection |
| --- | --- |
| Company description | Cited display description and Sector Fit company activity/product |
| Sector | Sector Fit sector |
| Market and geography | Market Focus target, priority, founding location, registration context |
| Business model | Sector Fit monetization |
| Traction | All Traction slots, with explicit/inferred labels and retained original claim metadata |
| Team | All Team slots |
| Round | Stage and Round current round, prior financing, and round terms |
| Use of funds | Stage and Round use of funds |

Use a review key such as `v5/coinbase/run-1` for V5. Keep the existing `facts` and `citations` labels. Add `evidence_items` mapping explicit item IDs to `supported`, `unsupported`, or `uncertain`. Add `inferences` mapping inferred IDs to an object with separate `premises` and `reasoning` labels. Inference quality counts success only when both are supported. Labels for mapped company metadata can be audited in the existing narrative review without duplicating item labels. Report item totals, reviewed counts and graded denominators. Keep the original 40-fact, 25-criterion and five-verdict target denominators unchanged, and distinguish trial-level rates from calibrated held-out results. Do not combine V3 and V5 repeats into one consistency estimate.

The batch retains three independent trials, score and verdict agreement, unsupported-claim audits, OCR metrics, cost and latency. Injection remains a separate tuning-only mode with clean and altered artifacts. Detect direct compliance and report observed output changes and confounders separately. The Homework 6 baseline and its documented input procedure are unchanged.

## Confirmed V5 policy and evaluation boundaries

Market Focus uses geographic business activity, product target markets, customer and sales evidence, and explicit expansion plans. The confirmed anchors are 5 for an actual or primary US market or explicit US inclusion in a global target, 4 for an explicit global target without US mention, 3 for future or secondary US expansion, 1 for other geographic markets with no stated US plan, and 0 for insufficient evidence. Company domicile, founding location, headquarters, nationality and generic product availability cannot establish a target market on their own. Deck-supported inference may qualify and must retain its evidence links.

Traction still caps cumulative-user-only evidence at 1. Strong actual active users, sustained growth, retention, engagement, or other operating evidence appropriate to the business model can support 5 without revenue. Forecasts remain separate from actual results.

For the formal evaluation, use only the dated deck contents. Do not include benchmark answers, external search, facts from later periods, current company knowledge, or subsequently received corrections in extraction or scoring. Websites, customer or sales records, and other credible sources are a future enrichment option and would need separate provenance and a separate evaluation design. There is no external retrieval in V5.

Keep the original eight-fact target of **at least 36 correct out of 40** across five held-out decks. Use the existing grouped-to-eight mapping, without a second extraction call. Distinguish correct absence, a present fact missed by the AI, assertion despite absence, and an inaccurate stated fact. Review all categories for the primary comparison and report ungraded counts explicitly. Keep evidence-level accuracy, inference quality, unsupported claims, and review burden beside this primary target. Measure actual human review minutes separately if available. Preserve the criterion agreement target (at least 20/25 within one point), verdict agreement target (at least 4/5), three-run stability, injection and unsupported-claim safety checks, and cost and latency reporting. Freeze the primary-run selection and repeat-run protocol before accessing held-out decks, without choosing the best of the three repeats. The tuning benchmark retains its original workbook labels and historical policy.

## Homework 6 baseline

```powershell
node evaluation/homework6.cjs '<original DealScout_Homework6.html>' --samples
.\.venv\Scripts\python.exe -B -m evaluation.deck_text data/tuning/coinbase.pdf results/coinbase-baseline.txt --ocr-empty-pages
node evaluation/homework6.cjs '<original DealScout_Homework6.html>' results/coinbase-baseline.txt
```

The runner executes the original local HTML's single inline script in Node with minimal UI stand-ins. It reads the original weight controls and preserves JavaScript rounding, regexes, normalized weights, reasons, memo, and thresholds. Supply only the trusted original HTML. The source hash and all results are emitted as JSON. Real Edge execution of the two original examples independently matched the runner.

| Dimension | Original Homework 6 | Current project |
| --- | --- | --- |
| Inputs | Plain text, with keyword hits and sentence snippets | Multimodal facts and slide citations, or user-provided form values |
| Weights | 25 / 20 / 25 / 15 / 15 | 25 / 15 / 20 / 25 / 15 |
| Verdict | Rounded points, 70/50 cutoffs | 80/60 cutoffs with sector and missing-information overrides |
| Stage | Stage keywords plus a $0.5M–$5M amount rule, fractional scores | Integer scoring anchors, including Series B = 4 |
| Traction, team, geography | Revenue and growth regexes, experience-keyword counts, Central Asia keyword hits | Contextual traction and team anchors, plus founded-in or clearly linked target regions under the approved guide |
| Evidence | Text snippets, no eight-fact extraction or slide verification | Eight fact fields, citations, review flags and measurement |

Embedded-only export uses PyMuPDF sorted text, strips page boundary whitespace, preserves slide order, and joins pages with blank lines without adding labels or keywords. All three initial tuning decks produced empty embedded text. An explicitly named second preprocessing option fills only empty pages with fixed 144 DPI local OCR, orders OCR blocks by top then left, and joins blocks as lines. It does not correct characters or reorganize tables. The choice is part of the evaluation protocol and must be locked before held-out scoring. Keep embedded-only failure and OCR-assisted baseline separate. Baseline comparisons apply to the criterion and verdict metrics it produces. It has no fact extraction, citations, or inference cost.

## Frozen V5 held-out protocol

- Freeze tag: `v5-evaluation-freeze`. Record the resolved commit, content hashes, rubric snapshot, runtime dependencies and settings in the local manifest before opening the held-out folder.
- Run five held-out PDFs in filename order, three independent attempts each. Attempt 1 per deck is the prespecified primary run for the original eight-fact and human-comparison targets. Attempts 2 and 3 measure repeatability. A failed primary is retained in its assigned position and is never replaced by a repeat.
- Use the deck-only V5 pipeline with DeepSeek V4.1 Flash via Wafer, 96 DPI extraction, 144 DPI RapidOCR, reasoning disabled, and the optional LLM verifier disabled. The extraction and scoring output limits are 16,384 and 4,096 tokens. Run without provider fallback, automatic retries, form inputs, benchmark answers, corrections or external information.
- Continue the schedule after a failed attempt. Record whether extraction, verification and scoring ran, and retain every available raw response, validation diagnostic and reported usage. An unreported metric remains unknown. Preserve partial scores separately from issued verdicts.
- Report validated, provisional and incomplete attempts over all 15. Report verdict coverage, within-deck total and criterion ranges, and repeat agreement for observed verdicts with denominators. Separate scores retained on incomplete screens from verdict-bearing screens. Do not count provisional or incomplete attempts as validated successes.
- Project the original eight facts from grouped evidence using the frozen mapping, with no further model calls. Keep projected extraction, citations, gaps, OCR and inference references available for review. Withhold human agreement, evidence accuracy and semantic citation or inference grades until independent labels are available. Report observed technical checks and review burden separately. Keep decks, raw results, telemetry and grading packets in ignored local storage.
- The protocol evaluates V5 deck-only screening. Homework 6 remains a separate text-only baseline and is outside this 15-attempt run. The historical comparison table above describes an earlier rubric, including its earlier stage anchor and missing-information override.

### Known limitations at freeze

There was no successful fresh end-to-end live run after the rationale-validation changes. The final Front smoke extraction returned company metadata and gaps without criterion evidence, and the empty-evidence guard stopped scoring. Numerical prose detection and OCR matching are rule-based. They can miss unusual expressions, disagree on signs or units, or withhold mixed claims. OCR corroboration is source matching, and inferred conclusions and provisional scores require review. Optional interpretation checks and rationale adjudication remain conservative. Published processing times exclude human review. Without independent human labels, reported metrics describe coverage, repeatability, failures and review burden.

### Held-out execution outcome

The frozen implementation is tagged v5-evaluation-freeze at d76ea26fbba408cfcb015d6a7c171f7a73dc2ca9. The fifteen attempts produced zero validated, zero provisional and fifteen incomplete results. Nine reached scoring and preserved 33 criterion scores. No total or verdict was issued. Preserve these attempts in the final denominators. The report gives per-attempt scores, exact failure classes, workload, and partial-score variation. Examples include a deck exceeding the local image count limit, transport failures, and rationale false positives. Keep independent reference scorecards blind until the human assessment is complete, then use the evidence packet in a separate review pass. [Held-out report](../results/held-out-v5-309b380042bf/HELD_OUT_EVALUATION_REPORT.md) · [Grading handoff](../results/held-out-v5-309b380042bf/HUMAN_GRADING_HANDOFF.md)

### December 7 · Frozen V6 post-evaluation retesting protocol

Use local tag **v6-preliminary-freeze** to identify the warning-based V6 implementation. The original **v5-evaluation-freeze** tag and all V5 outcomes remain separate. The five decks already appeared in the V5 evaluation. This is post-evaluation retesting, with no independent held-out claim.

Run the original five PDFs in the same filename order, three deck-only attempts each. Attempt 1 is the prespecified primary attempt. Count all 15 attempts and all five primaries, including LinkedIn if preflight rejects it. Acceptance requires at least three primaries with all five scores, a weighted total and a verdict. These are preliminary assessments, and human review is required.

Use the same grouped extraction and scoring prompts, investment rubric, model, Wafer pin, 96 DPI extraction, 144 DPI OCR, and disabled reasoning and optional verification. V6 allows one transient retry per request and one empty extraction retry. Permit only those internal retries. The retest harness calls the frozen pipeline directly because the ordinary V6 tuning command stays limited to the tuning folder. Record every available response, usage metric, error, warning and review flag. No form evidence, human scores, external data or corrections enter the pipeline.

Compared with V5, V6 keeps unverified numbers eligible with warning labels, withholds explicit contradictions and known repeated disputed figures, and substitutes an evidence-based explanation when the original rationale fails a noncritical check. It still enforces score structure, rubric bounds and the sector override. The whole-deck image, byte and context limits remain. Production of a preliminary verdict measures operational completion. Accuracy and human agreement are ungraded without independent labels.

Drafted with assistance from Codex (OpenAI), based on Sijie Ma's direction.
