"""Extract the eight pitch-deck facts and their slide citations."""

from dataclasses import dataclass
from json import dumps
from pathlib import Path

from .llm_client import OpenRouterClient, RequestMetrics
from .pdf_processor import process_pdf
from .schemas import DeckFacts

_PROMPT_PATH = Path(__file__).resolve().parents[1] / "prompts" / "extraction.txt"
_DEEPSEEK_FLASH = "deepseek/deepseek-v4.1-flash"
_DEEPSEEK_CONTEXT_LIMIT = 1_048_576
_DEEPSEEK_OUTPUT_LIMIT = 384_000


class ExtractionError(ValueError):
    """The whole deck cannot be sent or its evidence references are invalid."""


@dataclass(frozen=True, slots=True)
class ExtractionResult:
    facts: DeckFacts
    metrics: RequestMetrics
    slide_count: int
    estimated_request_bytes: int


def extract_deck(
    path: str | Path,
    client: OpenRouterClient,
    *,
    dpi: int = 144,
    max_request_bytes: int = 20 * 1024 * 1024,
    max_images: int = 32,
    max_output_tokens: int = 4096,
    reasoning_effort: str | None = None,
) -> ExtractionResult:
    """Extract eight facts with one request, including every slide in PDF order."""
    if min(max_request_bytes, max_images, max_output_tokens) <= 0:
        raise ValueError("Extraction limits must be positive.")
    prompt = _PROMPT_PATH.read_text(encoding="utf-8")
    slides = process_pdf(path, dpi=dpi)
    if len(slides) > max_images:
        raise ExtractionError(f"Deck has {len(slides)} slides, above the local {max_images}-image limit.")

    # Count base64 expansion without allocating another copy of the images.
    # Reserve bytes for JSON fields and request metadata around each slide.
    text_bytes = len(dumps(prompt, ensure_ascii=False).encode("utf-8"))
    text_bytes += len(dumps(DeckFacts.model_json_schema(), ensure_ascii=False).encode("utf-8"))
    for slide in slides:
        text_bytes += len(dumps(slide.embedded_text, ensure_ascii=False).encode("utf-8"))
    envelope_bytes = text_bytes + 2048 + 256 * len(slides)
    request_bytes = envelope_bytes + sum(4 * ((len(slide.png_bytes) + 2) // 3) for slide in slides)
    if request_bytes > max_request_bytes:
        raise ExtractionError(
            f"Estimated request is {request_bytes:,} bytes, above the local "
            f"{max_request_bytes:,}-byte limit."
        )

    if client.model_id == _DEEPSEEK_FLASH:
        # Budget one token per text byte and per 16x16 image patch as a local
        # screening estimate. Provider image tokenization can differ.
        image_budget = sum(
            ((slide.width_px + 15) // 16) * ((slide.height_px + 15) // 16)
            for slide in slides
        )
        if max_output_tokens > _DEEPSEEK_OUTPUT_LIMIT:
            raise ExtractionError("Requested output exceeds the DeepSeek output limit.")
        if envelope_bytes + image_budget + max_output_tokens > _DEEPSEEK_CONTEXT_LIMIT:
            raise ExtractionError("Estimated token budget exceeds the DeepSeek context window.")

    completion = client.complete_structured(
        prompt, DeckFacts, slides=slides, max_tokens=max_output_tokens,
        reasoning_effort=reasoning_effort,
    )
    for field in DeckFacts.model_fields:
        evidence = getattr(completion.content, field).evidence
        if any(number < 1 or number > len(slides) for number in evidence.slide_numbers):
            raise ExtractionError(f"{field} cites a slide outside the deck's 1–{len(slides)} range.")
        if evidence.verification != "pending":
            raise ExtractionError(f"{field} reports verification during extraction.")

    return ExtractionResult(completion.content, completion.metrics, len(slides), request_bytes)
