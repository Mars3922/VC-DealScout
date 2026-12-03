from io import BytesIO
from pathlib import Path

from PIL import Image
import pymupdf
import pytest

from src.pdf_processor import PDFProcessingError, process_pdf


def test_processes_all_pages_in_order_with_embedded_text(tmp_path: Path) -> None:
    path = tmp_path / "text.pdf"
    with pymupdf.open() as document:
        for label in ("First slide", "Second slide"):
            page = document.new_page(width=200, height=100)
            page.insert_text((20, 30), label)
        document.save(path)

    slides = process_pdf(path)

    assert [slide.slide_number for slide in slides] == [1, 2]
    assert [slide.embedded_text.strip() for slide in slides] == [
        "First slide",
        "Second slide",
    ]
    for slide in slides:
        with Image.open(BytesIO(slide.png_bytes)) as image:
            image.load()
            assert image.format == "PNG"
            assert image.size == (slide.width_px, slide.height_px) == (400, 200)
    assert list(tmp_path.iterdir()) == [path]


def test_renders_image_only_slide_at_custom_dpi(tmp_path: Path) -> None:
    path = tmp_path / "image-only.pdf"
    image_buffer = BytesIO()
    with Image.new("RGB", (20, 10), "red") as image:
        image.save(image_buffer, format="PNG")
    with pymupdf.open() as document:
        page = document.new_page(width=200, height=100)
        page.insert_image(page.rect, stream=image_buffer.getvalue())
        document.save(path)

    (slide,) = process_pdf(str(path), dpi=72)

    assert slide.slide_number == 1
    assert slide.embedded_text == ""
    with Image.open(BytesIO(slide.png_bytes)) as image:
        assert image.size == (slide.width_px, slide.height_px) == (200, 100)
        assert image.getpixel((100, 50)) == (255, 0, 0)


@pytest.mark.parametrize(
    ("contents", "message"),
    [
        (b"", "empty"),
        (b"plain text, not a PDF", "Could not open"),
        (b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog", "Could not open|damaged|no pages"),
        (
            b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
            b"2 0 obj\n<< /Type /Pages /Kids [] /Count 0 >>\nendobj\n"
            b"xref\n0 3\n0000000000 65535 f \n0000000009 00000 n \n"
            b"0000000058 00000 n \ntrailer\n<< /Size 3 /Root 1 0 R >>\n"
            b"startxref\n110\n%%EOF\n",
            "no pages",
        ),
    ],
)
def test_rejects_invalid_and_empty_pdfs(
    tmp_path: Path, contents: bytes, message: str
) -> None:
    path = tmp_path / "invalid.pdf"
    path.write_bytes(contents)

    with pytest.raises(PDFProcessingError, match=message):
        process_pdf(path)


def test_rejects_missing_file(tmp_path: Path) -> None:
    with pytest.raises(PDFProcessingError, match="Could not open"):
        process_pdf(tmp_path / "missing.pdf")


@pytest.mark.parametrize("dpi", [0, -1, 72.5, True])
def test_rejects_invalid_dpi(tmp_path: Path, dpi: int) -> None:
    with pytest.raises(ValueError, match="DPI must be a positive integer"):
        process_pdf(tmp_path / "not-opened.pdf", dpi=dpi)
