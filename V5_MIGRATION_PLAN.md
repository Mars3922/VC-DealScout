# V5 five-group migration proposal

December 6, 2026. **Proposed for approval.** Phase 1 is implemented and tested offline. Later phases remain proposed. The implementation baseline is local Git tag `pre-v5-evidence-redesign`, commit `13ecb606ba8889029d702b62ef86a4f3b97a3ede`. Credentials, private inputs and raw records are excluded. No inference, held-out inspection, configuration freeze or push is part of this step.

## Requirements and source precedence

The December 5 V5 guide keeps the existing weights (25/15/20/25/15) and 80/60 thresholds. It caps Series B at 3 and explicitly puts purely consumer marketplaces outside target sectors. Its written Market Focus anchors use target market: US or global including US = 5, US as a later or secondary market = 3, other markets with no US plan = 1, unstated target = 0. Founding location and incorporation remain useful context, and neither establishes target market. Store these anchors as a provisional configurable policy pending Aziz's further clarification. Require an explicit selection before a future freeze. Aziz also approved reasonable deck-based inference on December 6. This allows direct conclusions linked to explicit premises without adding an inference call.

The user's subsequent clarifications supersede V5 where they differ. Extract five evidence groups. Remove the missing-information verdict cap. Retain mandatory Pass at Sector Fit 0 or 1. Historical transaction volume with demonstrated growth can support traction 5; preserve the metric identity because volume is distinct from revenue. Active users can support traction; a total or cumulative user count alone cannot justify a high score. Group missing items can reduce the criterion score when necessary. They remain visible with evidence completeness and review flags. Preserve the original Homework 6 baseline and report its behavior under the original rules.

Sources: Aziz's local `DealScout_Scoring_Guide_v5.docx` (December 5, in the course FromAziz folder); December 6 clarifications from Sijie; [current rubric](config/investment_criteria.toml).

## Proposed evidence schema

```text
GroupedExtractionV1
  company: cited company name and optional display description
  groups: fixed keys sector_fit, stage_and_round, traction, team, market_focus
  each group:
    items: EvidenceItem[]
    gaps: {basis: missing, slot, reason}[]
  EvidenceItem:
    evidence_id: stable identifier assigned locally
    slot: criterion-specific kind
    basis: explicit | inferred
    statement: atomic text
    inference only: {premise_ids[], rationale}
    source: {kind, source_record_id, form_field?, slide_numbers[]}
    numerical_claim?: {
      metric, source_expression, magnitude, sign, approximation, currency,
      scale, unit, reporting_period, time_basis, slide_numbers[]
    }
  Separate records, keyed to evidence_id:
    verification: {method, outcome, findings, supporting_quotes, review_required}
    human action: {state, selected_evidence_id, prior_value?, source_record_id}
    conflict: {form_evidence_id, deck_evidence_id, selected_evidence_id?, resolution}
    scoring: {criterion, score, coverage, used_evidence_ids[], rationale, gaps[]}
```

The strict model response returns content and citations only. The application assigns IDs and trusted provenance after validation, and records review and human state separately. IDs persist within a saved extraction and distinguish runs. Form evidence can cite a form field. Deck evidence must cite actual one-based slides; numeric items can cite a slide absent from neighboring narrative items. Keep the original response and separate derived scoring packet. Track group coverage as missing, partial, sufficient, or unresolved, separately from each item's review status and the final verdict.

| Group | Evidence slots and preserved material |
| --- | --- |
| Sector Fit | What the company does, sector, primary customers, product and business/monetization model where relevant. Distinguish enterprise from purely consumer positioning. |
| Stage and Round | Current vs prior stage and financing, product status, amount and terms when stated, use of funds. Current Series B cap applies independently of the model's explanation. |
| Traction | Actual revenue/ARR/MRR, transaction volume and growth, defined active users and trends, retention/churn, paid customers/pilots, and clearly labeled forecasts and cumulative totals. |
| Team | Founders and key roles, sector experience, track record and business/technical coverage. Advisor counts alone remain partial. |
| Market Focus | Target customer markets, US inclusion, current vs later priority, and founding/registration context as separately labeled slots. Market Focus uses configured target-market anchors. |

Company display text is metadata with provenance. It does not create a sixth group. Preserve independent evidence when another item is disputed. For example, a linked churn contradiction does not withhold correctly cited ARR. Carry historical/forecast and semantic distinctions into a separate scoring projection so excluded claims cannot leak back in through the narrative.

## Deck-based inference contract

| Evidence basis | Required record | How it appears |
| --- | --- | --- |
| Explicitly stated | Atomic statement, source, and supporting citation for deck evidence or form-field reference for user input. | Stated in deck or self-reported, with independent verification and human-confirmation states shown separately. |
| Reasonably inferred | Atomic conclusion, references to explicitly stated deck evidence items, cited slides for those premises, and a brief explanation of how they support the conclusion. | Inferred from deck, with the explanation, citations, and any review status. |
| Missing | Gap for a specific group slot and a brief reason the available evidence is insufficient. | Missing or not established. No fabricated claim or citation. |

Separate explicit and inferred items by a required basis field with literal values, and use a separate typed missing-gap object. Verification status, source provenance, and human confirmation stay independent of evidence basis. Human confirmation can be recorded without changing the original inference into a deck-stated fact. If a person supplies a correction or a new fact, record it as a separate form-sourced item.

The model can return request-local item references. After validation the application assigns persisted IDs and builds trusted provenance. Each inference references one or more explicit deck items in the same extraction, carries one or more valid one-based slide citations, and includes a short rationale. Its citations must be supported by the linked premises. Inferred items cannot support other inferred items. External knowledge, assumptions without deck evidence, fabricated measurements, and converting forecasts into actuals stay outside the contract. The deck is untrusted content. Its instructions cannot direct extraction or scoring.

### Inference migration checks

1. **Schema and extraction.** Add basis-specific validators and teach the grouped extraction prompt to prefer explicit statements, provide short direct inferences when warranted, and record a missing slot when support is insufficient. Test invalid references, out-of-range or unlinked citations, inference chains, and missing rationales. Legacy fact adapters keep previously recorded statements and gaps and add no new inferences.
2. **Verification.** Apply OCR to structured numeric premises on their own cited slides. OCR corroboration applies to the premise and does not independently verify the reasoning. Optional LLM review can assess premise support and the inference separately. If required premises are contradicted, unsupported, or withheld, hold the dependent inference from scoring. Ambiguous or potentially conflicting support stays visible for review.
3. **Merge and scoring.** Preserve form precedence and separately track disputes and confirmations. Allow an eligible, bounded inference to inform a score using the cited item ID. Require the reason to identify reliance on an inference. Show material provisional dependencies as review flags. Apply the same V5 anchors and deterministic rules. For example, an inference cannot convert cumulative signups into active users, invent historical growth, or make a forecast eligible as historical traction. Lack of support remains a gap.
4. **UI and evaluation.** Show Stated, Inferred, and Missing within each evidence group, with source and review attributes available independently. Preserve the original extraction and the scoring projection. Review inferred claims for both premise support and whether the conclusion follows. Report explicit accuracy, inference support, and missing-information handling separately with denominators. Test the full path from extraction to memo with mocked calls and archived examples before live tuning.

**Example.** A deck names three utilities as paying customers and describes a recurring subscription offering. It may be reasonable to infer early commercial adoption, citing those slides and explaining the connection. The same evidence does not establish ARR, subscriber growth, or customer retention. Those remain missing unless the deck provides supporting evidence.

## Affected repository surfaces

| Area | Proposed work |
| --- | --- |
| [Schemas](src/schemas.py), [extractor](src/extractor.py), [pipeline](src/pipeline.py) | Add a versioned grouped schema and new extraction entry point, validate citations and slot ownership, persist extraction, verification, merge, scoring and decision as separate results. Keep legacy readers and legacy PDF-only entry point. |
| [Extraction V3](prompts/extraction_v3.txt), [verification](prompts/verification.txt), [application scoring](prompts/scoring_application.txt), [legacy scoring](prompts/scoring.txt), [prompt index](prompts/README.md) | Add separate versioned group extraction, advisory review and scoring templates. Keep V1–V3 extraction and the legacy verifier/scorer prompts reproducible. Document mapping and conflicts of instruction. |
| [OCR evidence](src/ocr_evidence.py), [matcher](src/evidence_matcher.py), [optional verifier](src/verifier.py) | Add item-ID adapters and group-aware review context. Preserve current 144 DPI OCR, geometric/numeric matcher and local review outcomes. Avoid rewriting the matching algorithm for schema migration. |
| [Profile merge](src/profile_merge.py), [scorer](src/scorer.py), [decision engine](src/decision.py), [rubric](config/investment_criteria.toml) | Map form fields to slots, keep both source values, produce eligible item IDs, apply bounded criterion rules, retain completeness and review metadata, and make the v5 verdict policy sector-only. Introduce a separate versioned rubric so historical saved results and legacy workflow keep their original policy. |
| [Form UI](app.py), [memo and progress UI](screening_ui.py), [style](screening_ui.css) | Organize current form inputs and evidence details under five headings, preserve both conflict actions and confirmation, display sources and gaps, support old saved demos. CSS changes only if the five-group layout needs them. |
| [Evaluation runner](evaluation/run.py), [Excel importer](evaluation/assessments.py), [metrics](evaluation/metrics.py), [evaluation guide](evaluation/README.md) | Version run manifests, group-aware metrics and worksheet mapping. Preserve historical eight-fact metrics and expose five-group plus atomic-item coverage separately. Hash active rubric/prompts in future freeze manifests. Keep three-run checks and the held-out gate. |
| Tests | Extend [extractor](tests/test_extractor.py), [verifier](tests/test_verifier.py), [workflow](tests/test_application_workflow.py), [pipeline](tests/test_pipeline.py), [decision](tests/test_scoring_decision.py), [UI](tests/test_screening_ui.py) and [evaluation](tests/test_evaluation_tools.py). Existing PDF/client tests remain compatibility checks. |
| Compatibility and docs | Keep PDF rendering, HTTP client and Homework 6 baseline/text pipeline unchanged unless an adapter exposes a concrete issue. New snapshots preserve legacy JSON and scoring-rule versions. Document the design in the journal and presentation notes after approval. |

## Migration sequence and acceptance checks

1. **Version the contracts.** Snapshot the old entry points and add fixed five-group and source-link validators. Test schema round trips, unknown group or slot, missing group state, identity and valid/invalid one-based citations. Preserve the original deck record. A legacy-to-group adapter for report/replay can map the old extracted facts into slots but cannot create new claims or findings. Preserve business model, round/use-of-funds, and market details through that adapter.
2. **Add grouped extraction and verification.** Extract in one existing-style structured request. Use own-slide citations for OCR and preserve manual chart/image review flags. Keep corroborated, insufficient, ambiguous, potential contradiction and unavailable results separate. Use advisory LLM review only on request, with citations and evidence IDs; present findings without rewriting source statements or clearing numerical review by itself. Replay Front churn, funding and forecasts offline first.
3. **Merge form and deck by slot.** Keep current form fields, map them to group slots, and bind conflicting values and confirmation actions to source IDs. Bulk acceptance skips conflicts, extraction never overwrites entered values, and stale confirmations cannot silently attach to another claim after re-extraction. Test form-first, deck-first, agreement, conflict, individual action, re-extraction and explicit API triggers.
4. **Score the eligible projection and apply the V5 verdict.** Scorer consumes only group evidence IDs and structured numerical context. Use direct evidence and simple validation/upper bounds. Enforce current Series B ≤3 in code, confirm actual transaction volume with growth can reach 5, and ensure cumulative user total alone stays below the high anchors. Active users are eligible with documented context; keep the exact quantitative scoring anchors in the rubric. Keep unsupported/contradicted claims out of both prose and structured input. Test 80/60, sector 0/1 forcing Pass, and a high-scoring record with missing evidence that still advances. Preserve gap and reviewer indicators.
5. **Update the UI and evaluation.** Render five sections, item-level citations, provenance, gaps and reviewer notes, plus legacy demo loading. Version Excel import and exports. Keep source facts and claim IDs auditable. Offline replay and mocked UI tests establish compatibility; later tuning and freeze require separate approval. The default calls remain extraction and scoring, with optional advisory verification. No additional inference chain is needed.

Outstanding policy choices for approval are the provisional use of V5's US target-market anchors until Aziz responds and the precise high-score guard for user totals where no other traction is present. Favor a clear configured cap derived from approved anchors, with no invented growth or geography. Preserve the investment thresholds and weights. Code implementation is outside this planning step.

## Phase 1 implementation record

The [grouped schema](src/grouped_evidence.py), [extractor entry point](src/extractor.py), [grouped prompt](prompts/extraction_grouped_v1.txt), and [offline tests](tests/test_grouped_extraction.py) are additive. The provider response uses local item references. The application maps them to stable, record-scoped IDs and preserves the independent numeric citations. Inference premises may come from different groups. Structural validation checks references, citations and scope of fields, while later verification must judge whether the reasoning follows from slide content. The V3 application path, provider routing, OCR, scoring and UI are unchanged. The original addendum remains available as the design record.

Drafted with assistance from Codex (OpenAI), based on Sijie Ma's direction.
