"""Import the course assessment template without evaluating Excel formulas."""
import posixpath
import re
from xml.etree import ElementTree as ET
from zipfile import ZipFile

FACTS = ("company_description", "sector", "market_and_geography", "business_model",
         "traction", "team", "round", "use_of_funds")
CRITERIA = ("sector_fit", "stage_and_round", "traction", "team", "market_focus")


def slides(value):
    if not value:
        return []
    groups = re.findall(r"(\d+)\s*[-–]\s*(\d+)|(\d+)", value)
    return sorted({number for a, b, single in groups
                   for number in (range(int(a), int(b) + 1) if a else (int(single),)) if number > 0})


def load_workbook(path, sheet_to_deck):
    """Only read explicitly selected sheets, mapped to the batch's deck IDs."""
    with ZipFile(path) as book:
        def xml(name):
            return ET.fromstring(book.read(name))
        strings = ["".join(t.text or "" for t in si.findall(".//{*}t"))
                   for si in xml("xl/sharedStrings.xml")] if "xl/sharedStrings.xml" in book.namelist() else []
        targets = {r.get("Id"): r.get("Target") for r in xml("xl/_rels/workbook.xml.rels")}
        sheets = {s.get("name"): next(v for k, v in s.attrib.items() if k.endswith("}id"))
                  for s in xml("xl/workbook.xml").findall(".//{*}sheet")}
        results = {}
        for sheet, deck in sheet_to_deck.items():
            target = targets[sheets[sheet]]
            member = target.lstrip("/") if target.startswith("/") else posixpath.normpath("xl/" + target)
            values = {}
            for cell in xml(member).findall(".//{*}c"):
                value = cell.findtext("{*}v", "")
                if cell.get("t") == "s":
                    value = strings[int(value)]
                elif cell.get("t") == "inlineStr":
                    value = "".join(t.text or "" for t in cell.findall(".//{*}t"))
                values[cell.get("r")] = value.strip()
            if (values.get("A6"), values.get("A17")) != ("Fact", "Criterion"):
                raise ValueError(f"{sheet}: unrecognized assessment layout.")
            get = lambda col, row: values.get(f"{col}{row}", "")
            facts = {}
            for row, name in enumerate(FACTS, 7):
                value, status = get("B", row), get("G", row)
                absent = re.sub(r"[^a-z]+", " ", (status or value).casefold()).strip() in {
                    "not in deck", "not stated", "not provided",
                }
                if value or absent:
                    facts[name] = {"status": "missing" if absent else "present",
                                   "value": None if absent else value, "slides": slides(get("F", row))}
            criteria = {}
            for row, name in enumerate(CRITERIA, 18):
                score = get("B", row)
                if score:
                    number = float(score)
                    if number not in range(6):
                        raise ValueError(f"{sheet}: invalid human score for {name}.")
                    criteria[name] = {"score": int(number), "reason": get("E", row), "slides": slides(get("F", row))}
            verdict = re.sub(r"[^a-z]+", "_", get("C", 27).casefold()).strip("_")
            verdict = {"advance_to_diligence": "advance", "ask_for_more_information": "ask_for_more"}.get(verdict, verdict)
            if verdict and verdict not in {"advance", "ask_for_more", "pass"}:
                raise ValueError(f"{sheet}: invalid manual verdict.")
            results[deck] = {"facts": facts, "criteria": criteria, "verdict": verdict or None}
        return results
