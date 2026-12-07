"""Grouped application input, item-level conflicts, and recorded user actions."""

from dataclasses import dataclass, replace
from hashlib import sha256
from typing import Literal

from pydantic import model_validator

from .extractor import GroupedExtractionResult
from .grouped_evidence import GROUP_SLOTS, DeckItem, EvidenceIdentity, GroupedModel, MissingGap
from .grouped_verification import GroupedVerification, ItemReview
from .schemas import ApplicationForm, NonEmptyText

GroupName = Literal["sector_fit", "stage_and_round", "traction", "team", "market_focus"]
_LEGACY_FORM_SLOTS = {
    "company_description": ("sector_fit", "company_activity"),
    "sector": ("sector_fit", "sector"),
    "business_model": ("sector_fit", "monetization"),
    "round": ("stage_and_round", "current_round"),
    "use_of_funds": ("stage_and_round", "use_of_funds"),
    "traction": ("traction", "other_traction"),
    "team": ("team", "experience"),
    "market_and_geography": ("market_focus", "target_market"),
    "founding_geography": ("market_focus", "founding_location"),
}


class GroupedFormItem(GroupedModel):
    group: GroupName
    slot: NonEmptyText
    value: NonEmptyText

    @model_validator(mode="after")
    def validate_slot(self):
        if self.slot not in GROUP_SLOTS[self.group]:
            raise ValueError("Form evidence slot does not belong to its group.")
        return self


class GroupedApplicationForm(GroupedModel):
    source_record_id: NonEmptyText
    company_name: str
    items: list[GroupedFormItem]

    @model_validator(mode="after")
    def unique_slots(self):
        if len({(item.group, item.slot) for item in self.items}) != len(self.items):
            raise ValueError("A form can contain only one entry per group and slot.")
        return self


def group_existing_form(form: ApplicationForm, *, source_record_id: str) -> GroupedApplicationForm:
    """Preserve existing form values while assigning each to its group and slot."""
    return GroupedApplicationForm(
        source_record_id=source_record_id, company_name=form.company_name,
        items=[GroupedFormItem(group=group, slot=slot, value=getattr(form, field))
               for field, (group, slot) in _LEGACY_FORM_SLOTS.items() if getattr(form, field).strip()],
    )


@dataclass(frozen=True, slots=True)
class FormEvidence:
    evidence_id: str
    source_record_id: str
    value: str


@dataclass(frozen=True, slots=True)
class EvidenceAction:
    action: Literal["confirm", "keep_form", "use_deck"]
    deck_evidence_id: str
    form_evidence_id: str | None


@dataclass(frozen=True, slots=True)
class MergedDeckItem:
    item: DeckItem
    identity: EvidenceIdentity
    review: ItemReview
    conflict: bool
    action: EvidenceAction | None
    eligible: bool
    held_reason: str | None

    @property
    def confirmed(self) -> bool:
        return self.action is not None and self.action.action in {"confirm", "use_deck"}


@dataclass(frozen=True, slots=True)
class MergedSlot:
    group: str
    slot: str
    form: FormEvidence | None
    form_selected: bool
    deck: tuple[MergedDeckItem, ...]
    gap: MissingGap | None


@dataclass(frozen=True, slots=True)
class GroupedProfile:
    original_form: GroupedApplicationForm
    original_extraction: GroupedExtractionResult | None
    slots: tuple[MergedSlot, ...]


def _normalize(value: str) -> str:
    return " ".join(value.casefold().split()).strip(".")


def _form_evidence(record_id, item):
    key = "\0".join((record_id, item.group, item.slot, item.value))
    return FormEvidence("form-" + sha256(key.encode()).hexdigest(), record_id, item.value)


def merge_grouped_profile(
    form: GroupedApplicationForm, deck: GroupedExtractionResult | None = None,
    verification: GroupedVerification | None = None, *,
    actions: tuple[EvidenceAction, ...] = (),
) -> GroupedProfile:
    """Keep provenance, dispositions, and original inputs in the grouped snapshot."""
    deck_ids = {identity.evidence_id for identity in deck.evidence_index.values()} if deck else set()
    if deck and (
        verification is None or verification.source_record_id != deck.source_record_id
        or verification.items.keys() != deck_ids
    ):
        raise ValueError("Grouped verification must belong to this complete extraction.")
    if verification and deck is None:
        raise ValueError("Verification requires its original extraction.")
    by_action = {action.deck_evidence_id: action for action in actions}
    if len(by_action) != len(actions):
        raise ValueError("An evidence item cannot have multiple active actions.")
    form_items = {(item.group, item.slot): _form_evidence(form.source_record_id, item) for item in form.items}
    slots = []
    for name, group in GROUP_SLOTS.items():
        source_group = getattr(deck.extracted.groups, name) if deck else None
        for slot in sorted(group):
            form_item = form_items.get((name, slot))
            form_id = form_item.evidence_id if form_item else None
            candidates = [item for item in source_group.items if item.slot == slot] if source_group else []
            gap = next((gap for gap in source_group.gaps if gap.slot == slot), None) if source_group else None
            if not (form_item or candidates or gap):
                continue
            explicit = any(item.basis == "explicit" for item in candidates)
            deck_items = []
            for item in candidates:
                identity = deck.evidence_index[item.ref]
                review = verification.items[identity.evidence_id]
                conflict = bool(form_item and _normalize(form_item.value) != _normalize(item.statement))
                action = by_action.get(identity.evidence_id)
                if action and action.form_evidence_id != form_id:
                    action = None
                if action:
                    if action.action == "keep_form" and not conflict:
                        raise ValueError("Keeping the form value requires a source conflict.")
                    if action.action == "use_deck" and (item.basis != "explicit" or not conflict):
                        raise ValueError("Only an explicit deck item can replace a conflicting form value.")
                    if action.action == "confirm" and (conflict or (item.basis == "inferred" and explicit)):
                        raise ValueError("This suggestion requires individual resolution or remains secondary.")
                    if action.action != "keep_form" and not review.eligible:
                        raise ValueError("Withheld evidence cannot be selected for scoring.")
                held = None
                if not review.eligible:
                    held = "Verification withheld this item."
                elif conflict and (not action or action.action != "use_deck"):
                    held = "The form value takes precedence over a differing deck value."
                elif item.basis == "inferred" and (explicit or form_item):
                    held = "An inference cannot take precedence over explicit or form evidence in this slot."
                deck_items.append(MergedDeckItem(item, identity, review, conflict, action, held is None, held))
            replacements = [item for item in deck_items if item.action and item.action.action == "use_deck"]
            if len(replacements) > 1:
                raise ValueError("Select at most one replacement for a form slot.")
            if replacements:
                selected = replacements[0].identity.evidence_id
                deck_items = [replace(item, eligible=False, held_reason="Another deck item was selected.")
                              if item.identity.evidence_id != selected and item.eligible else item
                              for item in deck_items]
            slots.append(MergedSlot(name, slot, form_item, bool(form_item and not replacements), tuple(deck_items), gap))

    eligible_ids = {item.identity.evidence_id for slot in slots for item in slot.deck if item.eligible}
    resolved = tuple(replace(slot, deck=tuple(
        replace(item, eligible=False, held_reason="A supporting premise is withheld in the merged profile.")
        if item.eligible and not set(item.identity.premise_ids) <= eligible_ids else item
        for item in slot.deck
    )) for slot in slots)
    return GroupedProfile(form, deck, resolved)


def bulk_grouped_confirmations(profile: GroupedProfile) -> tuple[EvidenceAction, ...]:
    """Confirm eligible explicit suggestions, skipping conflicts and inferences."""
    return tuple(
        EvidenceAction("confirm", item.identity.evidence_id, slot.form.evidence_id if slot.form else None)
        for slot in profile.slots for item in slot.deck
        if item.item.basis == "explicit" and item.eligible and not item.conflict and item.action is None
    )
