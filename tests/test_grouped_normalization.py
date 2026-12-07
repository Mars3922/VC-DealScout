import json
from pathlib import Path
import pytest

from src.grouped_evidence import GroupedDeckExtraction, build_evidence_index
from src.grouped_normalization import normalize_grouped_response
from test_grouped_extraction import grouped_output


def example():
    data = grouped_output()
    data["groups"]["traction"]["items"][0]["numerical_claim"]["evidence_components"] = [
        "FY 2025 transaction volume $5M"]
    return data


def test_normalizes_equivalent_notation_and_builds_stable_ids_without_rewriting_raw():
    data = example()
    claim = data["groups"]["traction"]["items"][0]["numerical_claim"]
    claim.update(magnitude="5000", scale="thousands", sign="positive", currency="USD", unit="USD")
    raw = json.dumps(data)
    checked = normalize_grouped_response(raw, 2)
    accepted = checked.extraction.groups.traction.items[0].numerical_claim
    assert (accepted.magnitude, accepted.scale, accepted.sign, accepted.currency) == ("5", "M", "unsigned", "$")
    assert checked.normalized[0].changes["magnitude"] == {"original": "5000", "normalized": "5"}
    assert not checked.quarantined and json.loads(raw) == data
    assert build_evidence_index(checked.extraction, "record") == build_evidence_index(
        normalize_grouped_response(raw, 2).extraction, "record"
    )


@pytest.mark.parametrize("bad_premise", ["missing", "segment", "volume"])
def test_invalid_inference_does_not_remove_independent_evidence(bad_premise):
    data = example()
    data["groups"]["sector_fit"]["items"][1]["premise_refs"] = [bad_premise]
    if bad_premise == "volume":
        data["groups"]["traction"]["items"][0]["numerical_claim"]["sign"] = "negative"
    checked = normalize_grouped_response(json.dumps(data), 2)
    assert [i.ref for i in checked.extraction.groups.sector_fit.items] == ["customers"]
    assert any(i.ref == "segment" for i in checked.quarantined)
    assert ("volume" in build_evidence_index(checked.extraction, "record")) == (bad_premise != "volume")
    assert GroupedDeckExtraction.model_validate_json(checked.extraction.model_dump_json(), strict=True)


def test_bad_numerical_metadata_blocks_cross_group_prose_but_not_unrelated_items():
    data = example()
    claim = data["groups"]["traction"]["items"][0]["numerical_claim"]
    claim["magnitude"] = "7"
    items = data["groups"]["sector_fit"]["items"]
    items.append({"basis": "explicit", "ref": "echo", "slot": "monetization",
                  "statement": "Transaction volume was $5M.", "slide_numbers": [2], "numerical_claim": None})
    items.append({"basis": "explicit", "ref": "new", "slot": "product",
                  "statement": "The company sells a billing tool.", "slide_numbers": [2], "numerical_claim": None})
    checked = normalize_grouped_response(json.dumps(data), 2)
    assert {event.ref for event in checked.quarantined} == {"volume", "echo"}
    assert {item.ref for item in checked.extraction.groups.sector_fit.items} == {"customers", "new", "segment"}


def test_replays_saved_front_raw_response_without_repairing_invalid_reference():
    root = Path(__file__).resolve().parents[1] / "results" / "front-v5-89f071aa95c4" / "run-1"
    artifact = next(root.rglob("validation-*.json"), None)
    if artifact is None:
        pytest.skip("Local Git-ignored Front diagnostic is unavailable.")
    original = artifact.read_bytes()
    raw = json.loads(original)["model_response"]
    result = normalize_grouped_response(raw, 21)
    retained = build_evidence_index(result.extraction, "offline-front")
    assert "sf-4" not in retained and "sf-3" in retained
    assert "tm-1" in retained
    # The reported minus sign is preserved until verification checks the slide.
    churn = next(item for item in result.extraction.groups.traction.items if item.ref == "tr-4")
    assert churn.numerical_claim.sign == "negative"
    assert result.normalized
    assert artifact.read_bytes() == original


def test_split_numeric_evidence_detects_reliable_churn_contradiction(monkeypatch):
    from src.ocr_evidence import verify_grouped_numerical_claims

    data = example()
    numeric = data["groups"]["traction"]["items"][0]["numerical_claim"]
    numeric.update(metric="monthly user churn", magnitude="3", sign="negative", currency=None,
                   scale="percent", unit="percent", reporting_period="monthly",
                   source_expression="-3% monthly user churn",
                   evidence_components=["monthly user churn", "-3%"])
    checked = normalize_grouped_response(json.dumps(data), 2)
    claim = checked.extraction.groups.traction.items[0].numerical_claim
    assert claim.sign == "negative"
    monkeypatch.setattr("src.ocr_evidence._read_pages", lambda *_: {
        2: {"deck": "test", "slide": 2, "width": 100, "height": 100, "blocks": [
            {"text": "~3% monthly user churn, negative net MRR churn.", "confidence": .99,
             "box_px": [[0, 0], [90, 0], [90, 10], [0, 10]]},
        ]}
    })
    result = verify_grouped_numerical_claims("unused.pdf", {"id": claim})
    assert result.findings[0].status == "potential_contradiction"


def test_quarantined_bare_count_cannot_reappear_in_related_prose():
    data = example()
    claim = data["groups"]["traction"]["items"][0]["numerical_claim"]
    claim.update(metric="active users", source_expression="500", evidence_components=["500 active users"],
                 magnitude="600", currency=None, scale=None, reporting_period=None)
    data["groups"]["traction"]["items"].append(
        {"basis": "explicit", "ref": "prose", "slot": "active_users", "statement": "Active users were 500.",
         "slide_numbers": [2], "numerical_claim": None}
    )
    checked = normalize_grouped_response(json.dumps(data), 2)
    assert {entry.ref for entry in checked.quarantined} == {"volume", "prose"}


@pytest.mark.parametrize(("expression", "magnitude", "sign", "scale", "unit", "currency"), [
    ("$10M", "10", "unsigned", "M", None, "$"),
    ("-3%", "3", "negative", None, "%", None),
    ("~5.4 times", "5.4", "unsigned", None, "times", None),
    ("+120,000", "120000", "positive", None, None, None),
    ("39", "39", "unsigned", None, None, None),
])
def test_wire_numeric_notation_is_derived(expression, magnitude, sign, scale, unit, currency):
    from test_grouped_extraction import as_wire

    raw = as_wire(example())
    claim = raw["groups"]["traction"]["items"][0]["numerical_claim"]
    claim.update(metric="Revenue", source_expression=expression, evidence_components=["Revenue", expression],
                 reporting_period=None)
    r = normalize_grouped_response(json.dumps(raw), 2, allow_legacy=False)
    number = r.extraction.groups.traction.items[0].numerical_claim
    assert (number.magnitude, number.sign, number.scale, number.unit, number.currency) == (
        magnitude, sign, scale, unit, currency)
    assert number.approximation == ("~" if expression.startswith("~") else None)


def test_wire_retains_literal_amount_without_guessing_reporting_period_or_actuality():
    from test_grouped_extraction import as_wire

    raw = as_wire(example())
    claim = raw["groups"]["traction"]["items"][0]["numerical_claim"]
    claim.update(metric="ARR", source_expression="$3M", evidence_components=["Projected ARR", "$3M"],
                 reporting_period="2028", time_basis="actual")
    checked = normalize_grouped_response(json.dumps(raw), 2, allow_legacy=False)
    numeric = checked.extraction.groups.traction.items[0].numerical_claim
    assert numeric.reporting_period is None and numeric.time_basis == "unspecified"
    assert numeric.please_verify and numeric.limitations
    assert numeric.currency == "$"


@pytest.mark.parametrize("mutation", [
    {"source_expression": "$10M–$12M"},
    {"source_expression": "$6M"},
    {"metric": "Revenue"},
    {"slide_numbers": [3]},
    {"magnitude": "5", "sign": "unsigned"},
])
def test_wire_quarantines_unanchored_or_ambiguous_amounts_and_extra_interpretations(mutation):
    from test_grouped_extraction import as_wire

    raw = as_wire(example())
    raw["groups"]["traction"]["items"][0]["numerical_claim"].update(mutation)
    checked = normalize_grouped_response(json.dumps(raw), 2, allow_legacy=False)
    assert not checked.extraction.groups.traction.items
    assert any(item.ref == "volume" for item in checked.quarantined)


@pytest.mark.parametrize(("archive", "metric", "parts"), [
    ("front-v5-literal-live-7531e1cb87/run-1", "monthly user churn", ["-3%", "monthly user churn"]),
    ("v5-five-tuning-faba24cc3e/frontapp/run-1", "monthly user churn", ["-3% monthly user churn"]),
    ("v5-final-five-1ebd4d84da/frontapp/run-1", "monthly user churn",
     ['Reported "monthly user churn" of "-3%"']),
    ("v5-stabilization-cdeb66a8f81a/frontapp/run-1", "User Churn", ["-3% monthly user churn"]),
])
def test_archived_front_churn_is_withheld(monkeypatch, archive, metric, parts):
    from src.extractor import GroupedExtractionResult
    from src.grouped_merge import GroupedApplicationForm, merge_grouped_profile
    from src.grouped_scoring import load_v5_rubric, prepare_grouped_scoring
    from src.grouped_verification import verify_grouped_evidence
    from src.llm_client import RequestMetrics

    trial_dir = Path(__file__).resolve().parents[1] / "results" / archive
    if not trial_dir.is_dir():
        pytest.skip("Private archived tuning records are unavailable.")
    trial = json.loads((trial_dir / "trial.json").read_bytes())
    deck_dir = trial_dir / Path(trial["extraction"]).parent.name
    deck = json.loads((deck_dir / "result.json").read_bytes())
    saved = deck["extraction"]
    raw = (deck_dir / "raw-model-response.txt").read_bytes()
    checked = normalize_grouped_response(raw.decode("utf-8-sig"), saved["slide_count"])
    identity = build_evidence_index(checked.extraction, saved["source_record_id"])
    extraction = GroupedExtractionResult(
        checked.extraction, saved["source_record_id"], identity, RequestMetrics(**saved["metrics"]),
        saved["slide_count"], saved["estimated_request_bytes"],
    )
    churn = next(item for item in checked.extraction.groups.traction.items
                 if getattr(item, "numerical_claim", None) and item.numerical_claim.metric == metric)
    assert list(churn.numerical_claim.evidence_components) == parts
    churn_id = identity[churn.ref].evidence_id
    pages = deck["verification"]["ocr"]["pages"]
    monkeypatch.setattr("src.ocr_evidence._read_pages", lambda _, numbers: {
        number: pages[str(number)] for number in numbers if str(number) in pages
    })
    verified = verify_grouped_evidence("unused.pdf", extraction)
    match = next(finding for finding in verified.ocr.findings if finding.field == churn_id)
    assert match.status == "potential_contradiction" and "sign" in match.reason
    assert not verified.items[churn_id].eligible
    profile = merge_grouped_profile(
        GroupedApplicationForm(company_name="", items=[], source_record_id="offline-front"), extraction, verified,
    )
    projection = prepare_grouped_scoring(profile, load_v5_rubric())
    assert churn_id in projection.excluded and churn_id not in projection.eligible
    assert any(item.source.group == "traction" for item in projection.eligible.values())
    assert (deck_dir / "raw-model-response.txt").read_bytes() == raw


@pytest.mark.parametrize(("context", "observations", "expected"), [
    ('Reported “monthly user churn” of “-3%”', ["~3% monthly user churn"], "potential_contradiction"),
    ('Reported "monthly user churn" of "-3%"', ["~3% annual user churn"], "insufficient"),
    ('Reported "monthly user churn" of "-3%"', ["~3% monthly user churn", "-4% monthly user churn"], "ambiguous"),
])
def test_wrapped_numeric_literal_still_requires_reliable_ocr_association(monkeypatch, context, observations, expected):
    from src.ocr_evidence import verify_grouped_numerical_claims

    data = example()
    numeric = data["groups"]["traction"]["items"][0]["numerical_claim"]
    numeric.update(metric="monthly user churn", magnitude="3", sign="negative", currency=None,
                   scale=None, unit="percent", reporting_period="monthly", time_basis="actual",
                   source_expression="-3%", evidence_components=[context])
    checked = normalize_grouped_response(json.dumps(data), 2)
    claim = checked.extraction.groups.traction.items[0].numerical_claim
    blocks = [
        {"text": line, "confidence": .99,
         "box_px": [[0, i * 20], [90, i * 20], [90, i * 20 + 10], [0, i * 20 + 10]]}
        for i, line in enumerate(observations)
    ]
    monkeypatch.setattr("src.ocr_evidence._read_pages", lambda *_: {
        2: {"deck": "test", "slide": 2, "width": 100, "height": 100, "blocks": blocks}
    })
    result = verify_grouped_numerical_claims("unused.pdf", {"id": claim})
    assert result.findings[0].status == expected
    assert list(claim.evidence_components) == [context]


@pytest.mark.parametrize(("observations", "expected"), [
    (["~7% quarterly cancellation rate, -7% net revenue cancellation rate."], "potential_contradiction"),
    (["~7% annual cancellation rate", "-7% net revenue cancellation rate"], "insufficient"),
    (["-7% quarterly cancellation rate", "~7% quarterly cancellation rate"], "ambiguous"),
    (["-7% quarterly cancellation rate", "~7% annual cancellation rate"], "corroborated"),
])
def test_qualified_metric_is_matched_as_one_source_association(monkeypatch, observations, expected):
    from src.ocr_evidence import verify_grouped_numerical_claims

    data = example()
    numeric = data["groups"]["traction"]["items"][0]["numerical_claim"]
    numeric.update(metric="Cancellation Rate", magnitude="7", sign="negative", currency=None,
                   scale=None, unit="percent", reporting_period=None, time_basis="actual",
                   source_expression="-7%", evidence_components=["-7% quarterly cancellation rate"])
    checked = normalize_grouped_response(json.dumps(data), 2)
    claim = checked.extraction.groups.traction.items[0].numerical_claim
    blocks = [
        {"text": line, "confidence": .99,
         "box_px": [[0, i * 20], [90, i * 20], [90, i * 20 + 10], [0, i * 20 + 10]]}
        for i, line in enumerate(observations)
    ]
    monkeypatch.setattr("src.ocr_evidence._read_pages", lambda *_: {
        2: {"deck": "test", "slide": 2, "width": 100, "height": 100, "blocks": blocks}
    })
    finding, = verify_grouped_numerical_claims("unused.pdf", {"id": claim}).findings
    assert finding.status == expected
    assert finding.review_required is (expected != "corroborated")
    assert claim.metric == "Cancellation Rate" and claim.source_expression == "-7%"
