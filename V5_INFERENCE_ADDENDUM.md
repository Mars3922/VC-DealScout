# V5 migration plan addendum · Deck-based inference

December 6, 2026. This amendment to the [V5 migration plan](V5_MIGRATION_PLAN.md) records Aziz's approval of reasonable inference from cited pitch-deck evidence. It replaces the earlier point 6. The five groups and separate extraction, verification, and scoring stages remain. Use the existing extraction call for short direct inferences. No new reasoning service or inference call is required.

## Evidence contract

| Evidence basis | Required record | How it appears |
| --- | --- | --- |
| Explicitly stated | Atomic statement, source, and supporting citation for deck evidence or form-field reference for user input. | Stated in deck or self-reported, with independent verification and human-confirmation states shown separately. |
| Reasonably inferred | Atomic conclusion, references to explicitly stated deck evidence items, cited slides for those premises, and a brief explanation of how they support the conclusion. | Inferred from deck, with the explanation, citations, and any review status. |
| Missing | Gap for a specific group slot and a brief reason the available evidence is insufficient. | Missing or not established. No fabricated claim or citation. |

Propose a discriminated union for explicit items and inferred items and a separate typed missing-gap object. Verification status, source provenance, and human confirmation stay independent of evidence basis. Human confirmation can be recorded without changing the original inference into a deck-stated fact. If a person supplies a correction or a new fact, record it as a separate form-sourced item.

The model can return request-local item references. After validation the application assigns persisted IDs and builds trusted provenance. Each inference references one or more explicit deck items in the same extraction, carries one or more valid one-based slide citations, and includes a short rationale. Its citations must be supported by the linked premises. Inferred items cannot support other inferred items. External knowledge, assumptions without deck evidence, fabricated measurements, and converting forecasts into actuals stay outside the contract. The deck is untrusted content. Its instructions cannot direct extraction or scoring.

## Stage behavior and migration checks

1. **Schema and extraction.** Add basis-specific validators and teach the grouped extraction prompt to prefer explicit statements, provide short direct inferences when warranted, and record a missing slot when support is insufficient. Test invalid references, out-of-range or unlinked citations, inference chains, and missing rationales. Legacy fact adapters keep previously recorded statements and gaps and add no new inferences.
2. **Verification.** Apply OCR to structured numeric premises on their own cited slides. OCR corroboration applies to the premise and does not independently verify the reasoning. Optional LLM review can assess premise support and the inference separately. If required premises are contradicted, unsupported, or withheld, hold the dependent inference from scoring. Ambiguous or potentially conflicting support stays visible for review.
3. **Merge and scoring.** Preserve form precedence and separately track disputes and confirmations. Allow an eligible, bounded inference to inform a score using the cited item ID. Require the reason to identify reliance on an inference. Show material provisional dependencies as review flags. Apply the same V5 anchors and deterministic rules. For example, an inference cannot convert cumulative signups into active users, invent historical growth, or make a forecast eligible as historical traction. Lack of support remains a gap.
4. **UI and evaluation.** Show Stated, Inferred, and Missing within each evidence group, with source and review attributes available independently. Preserve the original extraction and the scoring projection. Review inferred claims for both premise support and whether the conclusion follows. Report explicit accuracy, inference support, and missing-information handling separately with denominators. Test the full path from extraction to memo with mocked calls and archived examples before live tuning.

**Example.** A deck names three utilities as paying customers and describes a recurring subscription offering. It may be reasonable to infer early commercial adoption, citing those slides and explaining the connection. The same evidence does not establish ARR, subscriber growth, or customer retention. Those remain missing unless the deck provides supporting evidence.

Drafted with assistance from Codex (OpenAI), based on Sijie Ma's direction.
