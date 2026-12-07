"""Export independently recorded human assessments for offline evaluation only."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from .assessments import load_workbook


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workbook", type=Path)
    parser.add_argument("sheet_map", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    mapping = json.loads(args.sheet_map.read_text(encoding="utf-8-sig"))
    result = load_workbook(args.workbook, mapping)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump({"workbook": args.workbook.name, "sha256": sha256(args.workbook.read_bytes()).hexdigest(),
                   "assessments": result}, stream, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
