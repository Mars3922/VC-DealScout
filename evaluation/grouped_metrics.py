"""Map V5 deck evidence to historical facts without running inference."""

from .assessments import FACTS

FACT_SLOTS = {
    "company_description": {("sector_fit", "company_activity"), ("sector_fit", "product")},
    "sector": {("sector_fit", "sector")},
    "market_and_geography": {("market_focus", slot) for slot in
                             ("target_market", "market_priority", "founding_location", "registration_location")},
    "business_model": {("sector_fit", "monetization")},
    "traction": None,  # all traction slots, including forecasts which remain labeled
    "team": None,      # all team slots
    "round": {("stage_and_round", slot) for slot in ("current_round", "prior_funding", "round_terms")},
    "use_of_funds": {("stage_and_round", "use_of_funds")},
}


def project_grouped_facts(extraction):
    original = extraction["extracted"]
    index = extraction["evidence_index"]
    items = {index[item["ref"]]["evidence_id"]: {**item, "group": group}
             for group, section in original["groups"].items() for item in section["items"]}
    facts = {}
    mapping = {}
    for fact in FACTS:
        slots = FACT_SLOTS[fact]
        matches = [(key, item) for key, item in items.items()
                   if ((item["group"], item["slot"]) in slots if slots is not None else item["group"] == fact)]
        values, citations = [], set()
        if fact == "company_description" and original["company_description"]["value"]:
            metadata = original["company_description"]
            values.append(metadata["value"])
            citations.update(metadata["evidence"]["slide_numbers"])
        for _, item in matches:
            values.append(f"[{item['basis']}] {item['statement']}")
            citations.update(item["slide_numbers"])
            if item.get("numerical_claim"):
                citations.update(item["numerical_claim"]["slide_numbers"])
        mapping[fact] = [key for key, _ in matches]
        facts[fact] = {"value": "\n".join(dict.fromkeys(values)) or None, "evidence": {
            "status": "cited" if values else "not_in_deck", "slide_numbers": sorted(citations),
        }}
    return facts, mapping, items


def grade_grouped_items(items, reviews):
    explicit = {key for key, item in items.items() if item["basis"] == "explicit"}
    inferred = set(items) - explicit
    labels = reviews.get("evidence_items", {})
    reasoning = reviews.get("inferences", {})
    allowed = {"supported", "unsupported", "uncertain"}
    if set(labels) - explicit or any(label not in allowed for label in labels.values()):
        raise ValueError("Evidence-item grading requires explicit evidence IDs and valid labels.")
    if set(reasoning) - inferred or any(
        set(pair) != {"premises", "reasoning"} or any(label not in allowed for label in pair.values())
        for pair in reasoning.values()
    ):
        raise ValueError("Inference grading requires inferred IDs and separate premise/reasoning labels.")
    inferred_labels = {}
    for key, pair in reasoning.items():
        values = set(pair.values())
        inferred_labels[key] = ("unsupported" if "unsupported" in values else
                                "uncertain" if "uncertain" in values else "supported")
    def measure(ids, grades):
        checked = sum(label != "uncertain" for label in grades.values())
        yes = sum(label == "supported" for label in grades.values())
        return {"items": len(ids), "reviewed": len(grades), "correct": yes, "graded": checked,
                "fraction": yes / checked if checked else None}
    return {"evidence_accuracy": measure(explicit, labels),
            "inference_quality": measure(inferred, inferred_labels),
            "inference_labels": reasoning, "combined_labels": {**labels, **inferred_labels}}
