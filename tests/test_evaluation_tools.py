import json
from pathlib import Path
import shutil
import subprocess
from zipfile import ZipFile

import pytest

from evaluation.assessments import load_workbook, slides
from evaluation.metrics import grade, summarize
from evaluation.run import checked_decks


def test_template_import_ignores_blanks_and_uses_manual_verdict(tmp_path):
    path = tmp_path / "assessment.xlsx"
    with ZipFile(path, "w") as book:
        book.writestr("xl/workbook.xml", '<workbook xmlns:r="rel"><sheet name="Deck" r:id="r1"/></workbook>')
        book.writestr("xl/_rels/workbook.xml.rels", '<Relationships><Relationship Id="r1" Target="worksheets/s.xml"/></Relationships>')
        book.writestr("xl/worksheets/s.xml", '''<worksheet><sheetData>
          <c r="A6" t="inlineStr"><is><t>Fact</t></is></c>
          <c r="A17" t="inlineStr"><is><t>Criterion</t></is></c>
          <c r="B7" t="inlineStr"><is><t>Payments</t></is></c>
          <c r="F7" t="inlineStr"><is><t>2, 4-5</t></is></c>
          <c r="G8" t="inlineStr"><is><t>not in deck</t></is></c>
          <c r="B18"><v>4</v></c>
          <c r="C26" t="str"><f>VERDICT()</f><v>Pass</v></c>
          <c r="C27" t="inlineStr"><is><t>Ask for more</t></is></c>
        </sheetData></worksheet>''')
    human = load_workbook(path, {"Deck": "id"})["id"]
    assert slides("slides 2, 4–5") == [2, 4, 5]
    assert human["facts"]["company_description"]["slides"] == [2, 4, 5]
    assert human["facts"]["sector"]["status"] == "missing" and "traction" not in human["facts"]
    assert human["criteria"]["sector_fit"]["score"] == 4 and human["verdict"] == "ask_for_more"


def test_metrics_separate_support_corrob_and_missing():
    facts = {k: {"evidence": {"status": status, "slide_numbers": cites}} for k, status, cites in [
        ("company_description", "cited", [1, 2]), ("sector", "not_in_deck", []),
        ("traction", "cited", [2]), ("team", "not_in_deck", [])]}
    human = {"facts": {"company_description": {"status": "present", "slides": [1]},
                       "sector": {"status": "missing"}, "traction": {"status": "missing"},
                       "team": {"status": "present"}},
             "criteria": {"sector_fit": {"score": 4}}, "verdict": "pass"}
    extracted = {"extraction": {"slide_count": 2, "extracted": {"facts": facts, "numerical_claims": [{}]}},
                 "ocr": {"findings": [{"status": "corroborated", "review_required": False}]}}
    screening = {"decision": {"verdict": "pass", "total": 49, "review_flags": ["example"]},
                 "scoring": {"scores": {"sector_fit": {"score": 3}}}, "human_review_required": True}
    reviewed = {"facts": {"company_description": "incorrect"}, "claims": {"0": "unsupported"},
                "citations": {"company_description:1": "supported", "company_description:2": "unsupported"}}
    scored = grade({"status": "evidence_limited", "elapsed_seconds": 1}, extracted, screening, human, reviewed)
    assert scored["facts"]["team"] == "missed_present_fact"
    assert scored["facts"]["traction"] == "asserted_when_absent"
    assert scored["fact_accuracy"]["fraction"] == .25
    assert scored["citation_accuracy"]["fraction"] == .5
    assert scored["citation_in_range"]["fraction"] == 1
    assert scored["criterion_within_one"]["fraction"] == 1
    assert scored["unsupported_claims"]["human_labels"] == {"unsupported": 1}
    assert scored["ocr"] == {"corroborated": 1}
    provisional = summarize([scored, scored, scored])
    assert provisional["completed"] == 0 and provisional["provisional"] == 3
    assert provisional["criterion_within_one"]["graded"] == 0
    assert provisional["by_validation_outcome"]["provisional"]["criterion_within_one"]["graded"] == 3
    checked = {**scored, "validation_outcome": "validated"}
    summary = summarize([checked, checked, {**checked, "total": 51, "verdict": "ask_for_more"},
                         {**scored, "validation_outcome": "incomplete", "verdict": None, "total": None}])
    assert summary["three_completed"] and not summary["unanimous"]
    assert summary["incomplete"] == 1
    assert summary["score_range"] == 2 and summary["pairwise_verdict_agreement"]["correct"] == 1
    assert summary["api"]["cost"]["reported"] is None


def test_held_out_requires_approval_before_deck_lookup():
    with pytest.raises(ValueError, match="explicitly approved"):
        checked_decks("held_out", ["sentinel.pdf"], None)


def test_original_homework_samples_if_local():
    path = Path.home() / "Downloads/695 Introduction to AI Applications/Final Project/FromAziz/DealScout_Homework6.html"
    if not path.is_file() or not shutil.which("node"):
        pytest.skip("Original HTML and Node are local prerequisites.")
    root = Path(__file__).resolve().parents[1]
    report = json.loads(subprocess.check_output(["node", str(root/"evaluation/homework6.cjs"), str(path), "--samples"]))
    assert report["weights"] == {"sector": 25, "stage": 20, "traction": 25, "team": 15, "market": 15}
    assert [(r["total"], r["verdict"]) for r in report["results"].values()] == [
        (94, "Advance to diligence"), (17, "Pass")]
