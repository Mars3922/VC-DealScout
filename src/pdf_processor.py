"""Render PDF pages and retain embedded text with one-based slide numbers."""

from pathlib import Path

import pymupdf

from .schemas import Slide


class PDFProcessingError(ValueError):
    """A PDF could not be opened or read in full."""


def process_pdf(path: str | Path, *, dpi: int = 144) -> list[Slide]:
    """Read every slide in order and return its PNG bytes and embedded text."""
    if type(dpi) is not int or dpi <= 0:
        raise ValueError("DPI must be a positive integer.")

    pdf_path = Path(path)
    slides: list[Slide] = []
    slide_number = 0
    try:
        with pymupdf.open(pdf_path) as document:
            if not document.is_pdf:
                raise PDFProcessingError("The input file is not a PDF.")
            if document.needs_pass:
                raise PDFProcessingError("Password-protected PDFs are not supported.")
            if document.is_repaired:
                raise PDFProcessingError("The PDF is damaged and needs repair.")
            if not document.page_count:
                raise PDFProcessingError("The PDF contains no pages.")

            for slide_number, page in enumerate(document, start=1):
                text = page.get_text("text")
                pixmap = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
                slides.append(
                    Slide(
                        slide_number=slide_number,
                        embedded_text=text,
                        png_bytes=pixmap.tobytes("png"),
                        width_px=pixmap.width,
                        height_px=pixmap.height,
                    )
                )
    except pymupdf.EmptyFileError as error:
        raise PDFProcessingError("The PDF file is empty.") from error
    except (OSError, RuntimeError) as error:
        if slide_number:
            raise PDFProcessingError(f"Could not process PDF slide {slide_number}.") from error
        raise PDFProcessingError(f"Could not open PDF '{pdf_path.name}'.") from error

    return slides
