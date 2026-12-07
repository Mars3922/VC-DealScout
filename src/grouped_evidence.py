"""Contracts for the versioned, grouped pitch-deck extraction path."""

from hashlib import sha256
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .schemas import ExtractedFact, NonEmptyText, SlideNumber

GROUP_SLOTS = {
    "sector_fit": {"company_activity", "sector", "product", "primary_customers", "monetization"},
    "stage_and_round": {"product_status", "current_round", "prior_funding", "round_terms", "use_of_funds"},
    "traction": {"revenue", "transaction_volume", "growth", "active_users", "cumulative_users",
                 "retention", "customer_adoption", "capital_efficiency", "forecast", "other_traction"},
    "team": {"founders", "roles", "experience", "track_record", "coverage", "advisors"},
    "market_focus": {"target_market", "market_priority", "founding_location", "registration_location"},
}
Reference = Annotated[str, StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,47}$")]
Citations = Annotated[list[SlideNumber], Field(min_length=1)]


class GroupedModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LiteralNumericalEvidence(GroupedModel):
    """Model-supplied quotation and its evidence context."""

    metric: NonEmptyText
    reporting_period: NonEmptyText | None
    time_basis: Literal["actual", "forecast", "unspecified"]
    source_expression: NonEmptyText
    evidence_components: Annotated[list[NonEmptyText], Field(min_length=1, max_length=6)]
    slide_numbers: Citations
    please_verify: bool
    source_kind: Literal["text", "chart_data_label", "chart_estimate", "axis_tick", "unspecified"] = "unspecified"


class GroupedNumericalClaim(LiteralNumericalEvidence):
    """Strict internal projection after deterministic parsing."""

    magnitude: Annotated[str, StringConstraints(pattern=r"^\d+(?:\.\d+)?$")]
    sign: Literal["unsigned", "positive", "negative"]
    approximation: Literal["~", "≈", "about", "approximately"] | None
    currency: NonEmptyText | None
    scale: NonEmptyText | None
    unit: NonEmptyText | None
    limitations: tuple[str, ...] = ()


class ExplicitDeckItem(GroupedModel):
    basis: Literal["explicit"]
    ref: Reference
    slot: NonEmptyText
    statement: NonEmptyText
    slide_numbers: Citations
    numerical_claim: GroupedNumericalClaim | None


class InferredDeckItem(GroupedModel):
    basis: Literal["inferred"]
    ref: Reference
    slot: NonEmptyText
    statement: NonEmptyText
    slide_numbers: Citations
    premise_refs: Annotated[list[Reference], Field(min_length=1)]
    rationale: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


DeckItem = ExplicitDeckItem | InferredDeckItem


class MissingGap(GroupedModel):
    basis: Literal["missing"]
    slot: NonEmptyText
    reason: NonEmptyText


class EvidenceGroup(GroupedModel):
    items: list[DeckItem]
    gaps: list[MissingGap]


class EvidenceGroups(GroupedModel):
    sector_fit: EvidenceGroup
    stage_and_round: EvidenceGroup
    traction: EvidenceGroup
    team: EvidenceGroup
    market_focus: EvidenceGroup


class DraftExplicitItem(ExplicitDeckItem):
    numerical_claim: LiteralNumericalEvidence | None


class DraftEvidenceGroup(EvidenceGroup):
    items: list[DraftExplicitItem | InferredDeckItem]


class DraftEvidenceGroups(GroupedModel):
    sector_fit: DraftEvidenceGroup
    stage_and_round: DraftEvidenceGroup
    traction: DraftEvidenceGroup
    team: DraftEvidenceGroup
    market_focus: DraftEvidenceGroup


class GroupedDeckExtractionDraft(GroupedModel):
    """Wire schema. The model supplies citations and literal source evidence only."""

    company_name: ExtractedFact
    company_description: ExtractedFact
    groups: DraftEvidenceGroups


class GroupedDeckExtraction(GroupedModel):
    """Normalized extraction, before identity assignment and verification."""

    company_name: ExtractedFact
    company_description: ExtractedFact
    groups: EvidenceGroups

    @model_validator(mode="after")
    def validate_links(self):
        items = {}
        for name, group in self.groups:
            if not group.items and not group.gaps:
                raise ValueError(f"{name} needs evidence or a missing gap.")
            slots = {item.slot for item in group.items}
            gaps = [gap.slot for gap in group.gaps]
            if (slots | set(gaps)) - GROUP_SLOTS[name]:
                raise ValueError(f"{name} contains an unknown slot.")
            if slots.intersection(gaps) or len(gaps) != len(set(gaps)):
                raise ValueError(f"{name} has a duplicate gap or a gap for a populated slot.")
            for item in group.items:
                if item.ref in items:
                    raise ValueError("Evidence references must be unique across groups.")
                items[item.ref] = item
        for item in items.values():
            if isinstance(item, ExplicitDeckItem):
                continue
            if len(item.premise_refs) != len(set(item.premise_refs)):
                raise ValueError("An inference cannot repeat a premise reference.")
            premise_slides = set()
            for ref in item.premise_refs:
                premise = items.get(ref)
                if not isinstance(premise, ExplicitDeckItem):
                    raise ValueError("Inference premises must reference existing explicit deck items.")
                linked = set(premise.slide_numbers)
                if premise.numerical_claim:
                    linked.update(premise.numerical_claim.slide_numbers)
                if not linked.intersection(item.slide_numbers):
                    raise ValueError("Inference citations must include support from every linked premise.")
                premise_slides.update(linked)
            if not set(item.slide_numbers) <= premise_slides:
                raise ValueError("Inference cites a slide outside its linked premises.")
        return self


class DeckSource(GroupedModel):
    kind: Literal["pitch_deck"] = "pitch_deck"
    source_record_id: NonEmptyText
    slide_numbers: list[SlideNumber]


class EvidenceIdentity(GroupedModel):
    evidence_id: NonEmptyText
    group: NonEmptyText
    source: DeckSource
    numerical_source: DeckSource | None
    premise_ids: list[NonEmptyText]


def build_evidence_index(extraction: GroupedDeckExtraction, record_id: str) -> dict[str, EvidenceIdentity]:
    """Resolve untrusted request references into stable, record-scoped IDs."""
    def identity(ref):
        return "ev-" + sha256(f"{record_id}\0{ref}".encode()).hexdigest()

    return {
        item.ref: EvidenceIdentity(
            evidence_id=identity(item.ref), group=name,
            source=DeckSource(source_record_id=record_id, slide_numbers=item.slide_numbers),
            numerical_source=DeckSource(source_record_id=record_id, slide_numbers=item.numerical_claim.slide_numbers)
            if isinstance(item, ExplicitDeckItem) and item.numerical_claim else None,
            premise_ids=[identity(ref) for ref in item.premise_refs] if isinstance(item, InferredDeckItem) else [],
        )
        for name, group in extraction.groups for item in group.items
    }
