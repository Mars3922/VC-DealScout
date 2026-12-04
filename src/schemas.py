"""Define shared contracts for slides, facts, evidence, scores, and results."""

from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, model_validator


@dataclass(frozen=True, slots=True)
class Slide:
    """One rendered page. PNG bytes stay in memory and outside the LLM schema."""

    slide_number: int
    embedded_text: str
    png_bytes: bytes
    width_px: int
    height_px: int


SlideNumber = Annotated[int, Field(strict=True, ge=1)]
CriterionScoreValue = Annotated[int, Field(strict=True, ge=0, le=5)]
NonEmptyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Verdict = Literal["advance", "ask_for_more", "pass"]
VerificationStatus = Literal[
    "pending", "matched_slide_text", "model_supported", "unsupported"
]


class Evidence(BaseModel):
    """Citation and review state for one claim or score."""

    status: Literal["cited", "not_in_deck"]
    slide_numbers: list[SlideNumber]
    please_verify: bool
    verification: VerificationStatus

    @model_validator(mode="after")
    def check_citations(self) -> "Evidence":
        if self.status == "not_in_deck":
            if self.slide_numbers or self.please_verify or self.verification != "pending":
                raise ValueError("Missing information cannot carry a citation or verification result.")
        elif not self.slide_numbers:
            raise ValueError("Cited evidence requires at least one slide number.")
        return self


class ExtractedFact(BaseModel):
    value: NonEmptyText | None
    evidence: Evidence

    @model_validator(mode="after")
    def check_missing_value(self) -> "ExtractedFact":
        if (self.value is None) != (self.evidence.status == "not_in_deck"):
            raise ValueError("A fact has a null value exactly when it is missing.")
        return self


class DeckFacts(BaseModel):
    company_description: ExtractedFact
    sector: ExtractedFact
    market_and_geography: ExtractedFact
    business_model: ExtractedFact
    traction: ExtractedFact
    team: ExtractedFact
    round: ExtractedFact
    use_of_funds: ExtractedFact


FactName = Literal[
    "company_description", "sector", "market_and_geography", "business_model",
    "traction", "team", "round", "use_of_funds",
]


class NumericalClaim(BaseModel):
    field: FactName
    metric: NonEmptyText
    magnitude: Annotated[str, StringConstraints(pattern=r"^\d+(?:\.\d+)?$")]
    sign: Literal["unsigned", "positive", "negative"]
    approximation: Literal["~", "≈", "about", "approximately"] | None
    currency: NonEmptyText | None
    scale: NonEmptyText | None
    unit: NonEmptyText | None
    reporting_period: NonEmptyText | None
    time_basis: Literal["actual", "forecast", "unspecified"]
    source_expression: NonEmptyText
    evidence_components: Annotated[list[NonEmptyText], Field(min_length=1, max_length=6)]
    slide_numbers: Annotated[list[SlideNumber], Field(min_length=1)]


class StructuredDeckExtraction(BaseModel):
    facts: DeckFacts
    company_name: ExtractedFact
    founding_geography: ExtractedFact
    numerical_claims: list[NumericalClaim]


@dataclass(frozen=True, slots=True)
class NumericalClaimDiagnostic:
    claim_index: int
    field: FactName
    claim_slides: tuple[int, ...]
    parent_slides: tuple[int, ...]
    slides_outside_parent: tuple[int, ...]
    semantic_flags: tuple[str, ...]


class ApplicationForm(BaseModel):
    company_name: str = ""
    company_description: str = ""
    sector: str = ""
    market_and_geography: str = ""
    founding_geography: str = ""
    business_model: str = ""
    traction: str = ""
    team: str = ""
    round: str = ""
    use_of_funds: str = ""


class FieldConfirmation(BaseModel):
    deck_id: str
    value: str
    slide_numbers: tuple[SlideNumber, ...]
    primary_source: Literal["application_form", "pitch_deck"] = "pitch_deck"
    replaced_form_value: str | None = None


class ConflictResolution(BaseModel):
    deck_id: str
    primary_value: str


class CriterionScore(BaseModel):
    score: CriterionScoreValue
    reason: NonEmptyText
    evidence: Evidence

    @model_validator(mode="after")
    def check_missing_score(self) -> "CriterionScore":
        if self.evidence.status == "not_in_deck" and self.score != 0:
            raise ValueError("Missing criterion evidence requires a score of zero.")
        return self


class InvestmentScores(BaseModel):
    sector_fit: CriterionScore
    stage_and_round: CriterionScore
    traction: CriterionScore
    team: CriterionScore
    market_focus: CriterionScore


class ScreeningResult(BaseModel):
    facts: DeckFacts
    scores: InvestmentScores
    total: Annotated[int, Field(strict=True, ge=0, le=100)]
    verdict: Verdict
    verdict_override: Literal["sector_fit", "missing_information"] | None
