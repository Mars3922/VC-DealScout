"""Deterministically export embedded PDF text for the Homework 6 baseline."""
import argparse
from hashlib import sha256
from pathlib import Path

import pymupdf


def export_text(pdf: Path, output: Path, *, ocr_empty_pages=False):
    with pymupdf.open(pdf) as deck:
        pages = [page.get_text("text", sort=True).strip() for page in deck]
    if not pages:
        raise ValueError("The deck has no pages.")
    embedded = sum(bool(page) for page in pages)
    if ocr_empty_pages:
        from src.ocr_evidence import _read_pages
        empty = {index for index, value in enumerate(pages, 1) if not value}
        if empty:
            for index, info in _read_pages(pdf, empty).items():
                ordered = sorted(info["blocks"], key=lambda b: (
                    min(y for _, y in b["box_px"]), min(x for x, _ in b["box_px"]),
                ))
                pages[index - 1] = "\n".join(item["text"] for item in ordered)
    with output.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write("\n\n".join(pages) + "\n")
    return {"pages": len(pages), "pages_with_embedded_text": embedded,
            "pages_with_text": sum(bool(page) for page in pages),
            "preprocessing": "embedded_then_144dpi_ocr" if ocr_empty_pages else "embedded_only",
            "source_sha256": sha256(pdf.read_bytes()).hexdigest(),
            "text_sha256": sha256(output.read_bytes()).hexdigest()}


if __name__ == "__main__":
    import json
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--ocr-empty-pages", action="store_true")
    args = parser.parse_args()
    print(json.dumps(export_text(args.pdf, args.output, ocr_empty_pages=args.ocr_empty_pages), indent=2))
