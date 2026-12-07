"""Import the course assessment template without evaluating Excel formulas."""
from datetime import date, timedelta
from fractions import Fraction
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
        def worksheet(sheet):
            """Read saved cell values, including formula caches, without recalculation."""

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
            return values

        results = {}
        for sheet, deck in sheet_to_deck.items():
            values = worksheet(sheet)
            if values.get("A1") == "DEALSCOUT HAND SCORING":
                results[deck] = _load_hand_score(sheet, values, worksheet("Read me"), worksheet("Summary"))
                continue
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

def _load_hand_score(sheet, values, rules, summary):
    """Validate the saved tuning-score card against its workbook's own policy."""
    if values.get("G4") != "Tuning set" or values.get("D5") != "Minutes":
        raise ValueError(f"{sheet}: expected a tuning score card with recorded minutes.")
    criterion_labels = ("Sector fit", "Stage and round", "Traction", "Team", "Market focus")
    criteria = {}
    for row, key, label in zip(range(9, 14), CRITERIA, criterion_labels, strict=True):
        if values.get(f"B{row}") != label or values.get(f"D{row}") not in {"Yes", "No"}:
            raise ValueError(f"{sheet}: invalid criterion rows.")
        score = int(values[f"F{row}"])
        weight = int(values[f"E{row}"])
        points = Fraction(score * weight, 5)
        if not 0 <= score <= 5 or not values.get(f"C{row}") or points != Fraction(values[f"G{row}"]):
            raise ValueError(f"{sheet}: criterion score, reason, or cached points did not verify.")
        criteria[key] = {"score": score, "reason": values[f"C{row}"], "slides": [],
                         "not_in_deck": values[f"D{row}"] == "Yes", "weight": weight, "points": float(points)}
    weights = [int(rules[f"C{row}"]) for row in range(17, 22)]
    if [criterion["weight"] for criterion in criteria.values()] != weights or sum(weights) != 100:
        raise ValueError(f"{sheet}: criterion weights do not match the workbook settings.")
    total = Fraction(values["G14"])
    if total != sum(Fraction(item["score"] * item["weight"], 5) for item in criteria.values()):
        raise ValueError(f"{sheet}: cached total does not match the five scores.")
    missing = sum(item["not_in_deck"] for item in criteria.values())
    expected = "Pass"
    # Reproduce the answer key's historical rule, including its then-current missing cap.
    if criteria["sector_fit"]["score"] > int(rules["C25"]):
        if total >= int(rules["C23"]) and not missing:
            expected = "Advance"
        elif total >= int(rules["C24"]):
            expected = "Ask for more"
    minutes = Fraction(values["E5"])
    if minutes <= 0 or values["F15"] != expected:
        raise ValueError(f"{sheet}: recorded verdict or assessment time did not verify.")
    rows = [key[1:] for key, value in summary.items() if key.startswith("D") and value == values["C4"]]
    if len(rows) != 1:
        raise ValueError(f"{sheet}: expected one matching Summary row.")
    row = rows[0]
    if ([int(summary[f"{col}{row}"]) for col in "FGHIJ"] != [item["score"] for item in criteria.values()]
            or Fraction(summary[f"K{row}"]) != total or int(summary[f"L{row}"]) != missing
            or summary[f"M{row}"] != expected or Fraction(summary[f"N{row}"]) != minutes):
        raise ValueError(f"{sheet}: scores, verdict or minutes differ from the Summary.")
    scored_on = (date(1899, 12, 30) + timedelta(days=int(values["C5"]))).isoformat()
    return {"facts": {}, "criteria": criteria, "verdict": expected.lower().replace(" ", "_"),
            "recorded_verdict": values["F15"], "weighted_total": float(total),
            "assessment_minutes": float(minutes), "scored_on": scored_on,
            "source_sheet": sheet, "source_file": values["C4"],
            "benchmark_policy": "Workbook V5 with missing-information cap"}
