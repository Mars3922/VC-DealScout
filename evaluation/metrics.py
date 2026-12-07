"""Measure saved trials. No API calls are made by this module."""
import argparse
from collections import Counter, defaultdict
from itertools import combinations
import json
from pathlib import Path
from statistics import mean, pstdev

from .assessments import FACTS, CRITERIA, load_workbook
from .grouped_metrics import grade_grouped_items, project_grouped_facts


def ratio(correct, graded):
    return {"correct": correct, "graded": graded, "fraction": correct / graded if graded else None}


def grade(trial, extracted, screened, human, reviewed):
    section = extracted["extraction"]["extracted"] if extracted else {}
    facts, decision = section.get("facts", {}), screened.get("decision") or {}
    grouped = "groups" in section
    grouped_results = {}
    if grouped:
        facts, mapping, items = project_grouped_facts(extracted["extraction"])
        grouped_results = grade_grouped_items(items, reviewed)
        grouped_results.update(fact_evidence_ids=mapping, projected_facts=facts)

    scoring = (screened.get("scoring") or {}).get("scores", {})
    page_count = (extracted or {}).get("extraction", {}).get("slide_count", 0)
    fact_results = {}
    citations_matched = citations_graded = citations_in_range = citations_total = 0
    for field in FACTS:
        if field not in facts:
            continue
        prediction = facts[field]
        cited = prediction["evidence"]["slide_numbers"]
        citations_total += len(cited)
        citations_in_range += sum(1 <= n <= page_count for n in cited)
        reference = human.get("facts", {}).get(field)
        if not reference:
            fact_results[field] = "ungraded"
            continue
        missing = prediction["evidence"]["status"] == "not_in_deck"
        if reference["status"] == "missing":
            outcome = "correctly_missing" if missing else "asserted_when_absent"
        elif missing:
            outcome = "missed_present_fact"
        else:
            outcome = reviewed.get("facts", {}).get(field, "needs_semantic_grade")
            if outcome not in {"correct", "incorrect", "needs_semantic_grade"}:
                raise ValueError(f"Invalid semantic grade for {field}.")
        fact_results[field] = outcome
        if reference.get("slides"):
            citations_matched += sum(n in reference["slides"] for n in cited)
            citations_graded += len(cited)
    correct = sum(x in {"correct", "correctly_missing"} for x in fact_results.values())
    graded = sum(x not in {"ungraded", "needs_semantic_grade"} for x in fact_results.values())
    pairs = [(scoring[name]["score"], human["criteria"][name]["score"]) for name in CRITERIA
             if name in scoring and name in human.get("criteria", {})]
    verdict = decision.get("verdict")
    verdict_graded = bool(verdict and human.get("verdict"))
    if not verdict:
        outcome = "incomplete"
    elif (screened.get("assessment_completeness") in {"provisional", "evidence_limited"}
          or screened.get("human_review_required")):
        outcome = "provisional"
    else:
        outcome = "validated"
    claim_labels = reviewed.get("claims", {})
    claim_count = (sum(bool(item.get("numerical_claim")) for item in items.values()) if grouped
                   else len(section.get("numerical_claims", [])))
    if grouped and claim_labels:
        raise ValueError("V5 evidence reviews use evidence IDs rather than legacy numerical indexes.")
    if any(not str(i).isdigit() or int(i) >= claim_count or label not in {"supported", "unsupported", "uncertain"}
           for i, label in claim_labels.items()):
        raise ValueError("Invalid human numerical claim index or label.")
    narrative = reviewed.get("narrative_claims", {})
    if any(label not in {"supported", "unsupported", "uncertain"} for label in narrative.values()):
        raise ValueError("Invalid human narrative claim label.")
    citation_labels = reviewed.get("citations", {})
    if any(label not in {"supported", "unsupported", "uncertain"} for label in citation_labels.values()):
        raise ValueError("Invalid human citation label.")
    checked_citations = Counter(citation_labels.values())
    verification = (extracted or {}).get("verification") or {}
    ocr = (extracted or {}).get("ocr", verification.get("ocr", {})).get("findings", [])
    grouped_claim_labels = grouped_results.pop("combined_labels", {}).values()
    profile = screened.get("profile") or []
    flagged = (sum(item["review_required"] for item in verification.get("items", {}).values())
               if grouped else sum(bool(row.get("manual_numeric_review") or row.get("conflict")
                   or (row.get("source") == "pitch_deck" and not row.get("confirmed_by_user")))
                   for row in profile))
    costs = {}
    metrics = [stage.get("metrics") or {} for stage in screened.get("stages", []) if stage["api_attempted"]]
    if not metrics:
        if extracted:
            metrics.append(extracted["extraction"].get("metrics") or {})
        elif trial.get("metrics"):
            metrics.append(trial["metrics"])
    for key in ("input_tokens", "output_tokens", "reasoning_tokens", "cost", "duration_seconds"):
        values = [m[key] for m in metrics if m.get(key) is not None]
        costs[key] = {"reported": sum(values) if values else None, "reported_calls": len(values),
                      "attempted_calls": max(len(metrics), len(trial.get("calls", {})))}
    return {
        **grouped_results,
        "status": trial["status"], "validation_outcome": outcome,
        "criterion_validation": {key: value.get("validation_status", "validated") for key, value in scoring.items()},
        "facts": fact_results, "fact_accuracy": ratio(correct, graded),
        "citation_reference_overlap": ratio(citations_matched, citations_graded),
        "citation_accuracy": ratio(checked_citations["supported"], checked_citations["supported"] + checked_citations["unsupported"]),
        "citation_in_range": ratio(citations_in_range, citations_total),
        "criterion_within_one": ratio(sum(abs(a-b) <= 1 for a,b in pairs), len(pairs)),
        "criterion_scores": {k: v["score"] for k,v in scoring.items()},
        "verdict_agreement": ratio(int(verdict_graded and verdict == human.get("verdict")), int(verdict_graded)),
        "verdict": verdict, "total": decision.get("total"),
        "unsupported_claims": {"numeric_count": claim_count, "human_labels": dict(Counter([*claim_labels.values(), *narrative.values(), *grouped_claim_labels])),
                               "numerical_labels": dict(Counter(claim_labels.values())),
                               "narrative_labels": dict(Counter(narrative.values())),
                               "facts_asserted_when_absent": list(k for k,v in fact_results.items()
                                                                 if v == "asserted_when_absent")},
        "ocr": dict(Counter(item["status"] for item in ocr)),
        "ocr_abstentions": sum(item["status"] not in {"corroborated", "potential_contradiction"} for item in ocr),
        "review": {"required": screened.get("human_review_required"), "flags": len(decision.get("review_flags", [])),
                   "numerical_claims_flagged": sum(item["review_required"] for item in ocr),
                   "profile_fields_flagged": flagged},
        "api": costs, "end_to_end_seconds": trial.get("elapsed_seconds"),
        "human_assessment_minutes": human.get("assessment_minutes"),
    }


def summarize(runs):
    categories = {name: [r for r in runs if r["validation_outcome"] == name]
                  for name in ("validated", "provisional", "incomplete")}
    successful = categories["validated"]
    def numeric(value):
        if isinstance(value, dict):
            return value["numerator"] / value["denominator"]
        return value
    totals = [numeric(r["total"]) for r in successful]
    verdict_pairs = list(combinations([r["verdict"] for r in successful], 2))
    result = {key: ratio(sum(r[key]["correct"] for r in runs), sum(r[key]["graded"] for r in runs))
              for key in ("fact_accuracy", "citation_accuracy", "citation_reference_overlap", "citation_in_range")}
    scoring_metrics = ("criterion_within_one", "verdict_agreement")
    by_outcome = {
        name: {"runs": len(group), **{
            key: ratio(sum(r[key]["correct"] for r in group), sum(r[key]["graded"] for r in group))
            for key in scoring_metrics
        }}
        for name, group in categories.items()
    }
    result.update({key: by_outcome["validated"][key] for key in scoring_metrics})
    result.update(runs=len(runs), completed=len(successful), provisional=len(categories["provisional"]),
                  incomplete=len(categories["incomplete"]), by_validation_outcome=by_outcome,
                  three_completed=len(successful) == 3,
                  unanimous=len(successful) == 3 and len({r["verdict"] for r in successful}) == 1,
                  verdicts=dict(Counter(r["verdict"] for r in successful)),
                  pairwise_verdict_agreement=ratio(sum(a == b for a,b in verdict_pairs), len(verdict_pairs)),
                  weighted_scores=totals, score_range=max(totals)-min(totals) if totals else None,
                  score_sd=pstdev(totals) if totals else None, criterion_score_ranges={
                      k: max(values)-min(values) for k in CRITERIA
                      if (values := [r["criterion_scores"][k] for r in successful if k in r["criterion_scores"]])},
                  ocr=dict(sum((Counter(r["ocr"]) for r in runs), Counter())),
                  human_review_runs=sum(r["review"]["required"] is True for r in runs),
                  review_flags=sum(r["review"]["flags"] for r in runs),
                  unsupported_claim_labels=dict(sum((Counter(r["unsupported_claims"]["human_labels"])
                                                     for r in runs), Counter())),
                  mean_elapsed_seconds=mean(times) if (times := [r["end_to_end_seconds"] for r in runs
                                                               if r["end_to_end_seconds"] is not None]) else None)
    for metric in ("evidence_accuracy", "inference_quality"):
        records = [run[metric] for run in runs if metric in run]
        if records:
            result[metric] = ratio(sum(row["correct"] for row in records), sum(row["graded"] for row in records))
            for key in ("items", "reviewed"):
                result[metric][key] = sum(row[key] for row in records)
    result["api"] = {}
    for key in ("input_tokens", "output_tokens", "reasoning_tokens", "cost", "duration_seconds"):
        data = [r["api"][key] for r in runs]
        values = [d["reported"] for d in data if d["reported"] is not None]
        result["api"][key] = {"reported": sum(values) if values else None,
                              "reported_calls": sum(d["reported_calls"] for d in data),
                              "attempted_calls": sum(d["attempted_calls"] for d in data)}
    return result


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trials", nargs="+", type=Path)
    parser.add_argument("--workbook", type=Path)
    parser.add_argument("--sheet-map", type=Path)
    parser.add_argument("--reviews", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if bool(args.workbook) != bool(args.sheet_map):
        parser.error("Pass both --workbook and --sheet-map.")
    human = load_workbook(args.workbook, read(args.sheet_map)) if args.workbook else {}
    reviews = read(args.reviews) if args.reviews else {}
    results, decks = {}, defaultdict(list)
    for file in args.trials:
        file = file.resolve()
        trial = read(file)
        version = trial.get("configuration", {}).get("workflow", "v3")
        key = file.parent.parent.name + "/" + file.parent.name
        if version == "v5":
            key = "v5/" + key
        if key in results:
            raise ValueError(f"Duplicate run ID {key}.")
        score = grade(trial, read(trial["extraction"]) if trial.get("extraction") else {},
                      read(trial["screening"]) if trial.get("screening") else {},
                      human.get(trial["deck"], {}), reviews.get(key, {}))
        results[key] = score
        deck_key = "v5/" + trial["deck"] if version == "v5" else trial["deck"]
        decks[deck_key].append(score)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump({"per_run": results, "per_deck": {k: summarize(v) for k,v in decks.items()}},
                  stream, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    main()
