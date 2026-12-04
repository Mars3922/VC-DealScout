"""Merge user input and deck suggestions without changing either source."""

from dataclasses import dataclass
import re
from typing import Literal, Mapping

from .ocr_evidence import OCRFinding
from .schemas import (
    ApplicationForm, ConflictResolution, FieldConfirmation, NumericalClaim,
    NumericalClaimDiagnostic, StructuredDeckExtraction,
)

_ABSENT = {"not in deck", "not stated", "unknown", "not provided"}


@dataclass(frozen=True, slots=True)
class ProfileNumericalClaim:
    claim: NumericalClaim
    diagnostic: NumericalClaimDiagnostic


@dataclass(frozen=True, slots=True)
class ProfileField:
    name: str
    value: str | None
    source: Literal["missing", "application_form", "pitch_deck"]
    confirmed_by_user: bool
    supporting_slides: tuple[int, ...]
    deck_value: str | None
    deck_slides: tuple[int, ...]
    deck_id: str | None
    conflict: bool
    conflict_resolved: bool
    ocr_findings: tuple[OCRFinding, ...]
    confirmation: FieldConfirmation | None
    manual_numeric_review: bool
    numerical_claims: tuple[ProfileNumericalClaim, ...] = ()

    @property
    def needs_review(self) -> bool:
        return (
            (self.source == "pitch_deck" and not self.confirmed_by_user)
            or (self.conflict and not self.conflict_resolved)
            or self.manual_numeric_review
            or (bool(self.supporting_slides) and any(finding.review_required for finding in self.ocr_findings))
            or (self.source == "pitch_deck" and any(
                item.diagnostic.semantic_flags or item.diagnostic.slides_outside_parent for item in self.numerical_claims
            ))
        )


def _text(value: str) -> str:
    return " ".join(value.casefold().split()).strip(".")


def merge_profile(
    form: ApplicationForm,
    deck: StructuredDeckExtraction | None = None,
    *,
    deck_id: str | None = None,
    ocr_findings: tuple[OCRFinding, ...] = (),
    claim_diagnostics: tuple[NumericalClaimDiagnostic, ...] = (),
    confirmations: Mapping[str, FieldConfirmation] | None = None,
    resolutions: Mapping[str, ConflictResolution] | None = None,
) -> tuple[ProfileField, ...]:
    """Default to the user's current value. Compare semantics conservatively."""
    if deck is not None and not deck_id:
        raise ValueError("An extracted deck needs a stable record ID.")
    rows = []
    for name, supplied in form:
        supplied = supplied.strip()
        explicitly_missing = _text(supplied) in _ABSENT
        fact = None
        if deck is not None:
            fact = getattr(deck, name) if name in {"company_name", "founding_geography"} else getattr(deck.facts, name)
        suggestion = fact.value if fact else None
        deck_slides = tuple(fact.evidence.slide_numbers) if suggestion else ()
        confirmation = (confirmations or {}).get(name)
        if confirmation and confirmation.value != supplied:
            confirmation = None
        conflict = bool(supplied and suggestion and _text(supplied) != _text(suggestion))
        resolution = (resolutions or {}).get(name)
        resolved = bool(conflict and resolution and resolution.deck_id == deck_id
                        and resolution.primary_value == supplied)
        value = (None if explicitly_missing else supplied) if supplied else suggestion
        source = confirmation.primary_source if confirmation else (
            "application_form" if supplied else "pitch_deck" if suggestion else "missing"
        )
        supporting = deck_slides if value and not conflict else ()
        findings = tuple(item for item in ocr_findings if item.field == name)
        numbers = tuple(ProfileNumericalClaim(deck.numerical_claims[diagnostic.claim_index], diagnostic)
                        for diagnostic in claim_diagnostics if deck and diagnostic.field == name)
        # Keep the extractor's image/chart flags, even on corroborated numbers.
        numerical_review = bool(supporting and fact and fact.evidence.please_verify)
        if source == "pitch_deck" and value and any(char.isdigit() for char in value) and not (findings and supporting):
            numerical_review = True
        rows.append(ProfileField(
            name, value, source, bool(confirmation), supporting, suggestion, deck_slides, deck_id,
            conflict, resolved, findings, confirmation, numerical_review,
            numbers,
        ))
    return tuple(rows)


def accept_suggestions(
    form: ApplicationForm, rows: tuple[ProfileField, ...], *, field: str | None = None,
) -> tuple[ApplicationForm, dict[str, FieldConfirmation]]:
    """Bulk acceptance skips conflicts. A single named field is an explicit choice."""
    values = form.model_dump()
    accepted = {}
    for row in rows:
        if not row.deck_value or not row.deck_id:
            continue
        if (field is not None and row.name != field) or (field is None and row.conflict):
            continue
        previous = values[row.name]
        value = (values[row.name].strip() or row.deck_value) if not row.conflict else row.deck_value
        values[row.name] = value
        origin = "application_form" if row.source == "application_form" and not row.conflict else "pitch_deck"
        accepted[row.name] = FieldConfirmation(
            deck_id=row.deck_id, value=value, slide_numbers=row.deck_slides, primary_source=origin,
            replaced_form_value=previous if row.conflict else None,
        )
    return ApplicationForm.model_validate(values), accepted
