import json
from dataclasses import replace

import httpx
import pymupdf
import pytest

from src.extractor import GroupedExtractionResult
from src.grouped_evidence import GroupedDeckExtraction, build_evidence_index
from src.grouped_merge import (
    EvidenceAction, bulk_grouped_confirmations, group_existing_form, merge_grouped_profile,
)
from src.grouped_verification import verify_grouped_evidence
from src.llm_client import OpenRouterClient, RequestMetrics
from src.schemas import ApplicationForm
from test_grouped_extraction import grouped_output


def fixture(record_id="deck-1", *, numeric=True):
    raw = grouped_output()
    traction = raw["groups"]["traction"]["items"]
    if numeric:
        inferred = raw["groups"]["sector_fit"]["items"][1]
        inferred["premise_refs"].append("volume")
        inferred["slide_numbers"].append(2)
        # Separate explicit evidence in the same group remains independently eligible.
        traction.append({"basis": "explicit", "ref": "pilot", "slot": "customer_adoption",
                         "statement": "Two utilities began pilots.", "slide_numbers": [1],
                         "numerical_claim": None})
    else:
        traction[0]["numerical_claim"] = None
    extraction = GroupedDeckExtraction.model_validate(raw)
    return GroupedExtractionResult(
        extraction, record_id, build_evidence_index(extraction, record_id),
        RequestMetrics("deepseek/deepseek-v4.1-flash", None, None, None, 0), 2, 0,
    )


def id_for(deck, ref):
    return deck.evidence_index[ref].evidence_id


def flattened(profile):
    return {item.item.ref: item for slot in profile.slots for item in slot.deck}


def test_ocr_contradiction_is_item_scoped_and_blocks_dependent_inference(monkeypatch):
    deck = fixture()
    raw = deck.extracted.model_dump()
    numeric = raw["groups"]["traction"]["items"][0]["numerical_claim"]
    numeric["reporting_period"] = "2025"
    numeric["evidence_components"] = ["transaction volume $5M in 2025"]
    extracted = GroupedDeckExtraction.model_validate(raw)
    deck = replace(deck, extracted=extracted)
    captured = []

    def pages(path, wanted):
        captured.append(wanted)
        return {2: {"deck": "test", "slide": 2, "width": 100, "height": 100, "blocks": [{
            "text": "transaction volume $6M in 2025", "confidence": .99,
            "box_px": [[0, 0], [90, 0], [90, 10], [0, 10]],
        }]}}
    monkeypatch.setattr("src.ocr_evidence._read_pages", pages)
    result = verify_grouped_evidence("unused.pdf", deck)
    volume, segment, pilot = [result.items[id_for(deck, ref)] for ref in ("volume", "segment", "pilot")]
    assert captured == [{2}]
    assert result.ocr.findings[0].field == volume.evidence_id
    assert result.ocr.findings[0].status == "potential_contradiction"
    assert not volume.eligible and not segment.eligible and pilot.eligible
    assert segment.blocked_premise_ids == (volume.evidence_id,)
    assert segment.reasoning_assessment == "not_assessed"
    assert deck.extracted.groups.traction.items[0].numerical_claim.source_expression == "$5M"


def test_policy_withholding_and_provisional_structurally_valid_inference(monkeypatch):
    deck = fixture(numeric=False)
    original = verify_grouped_evidence("unused.pdf", deck)
    segment_id = id_for(deck, "segment")
    assert original.items[segment_id].eligible
    assert original.items[segment_id].review_required
    assert original.items[segment_id].reasoning_assessment == "not_assessed"
    assert original.advisory_metrics is None
    updated = verify_grouped_evidence("unused.pdf", deck, withheld_ids=frozenset({id_for(deck, "customers")}))
    assert not updated.items[segment_id].eligible and updated.items[id_for(deck, "volume")].eligible


def test_optional_advisory_distinguishes_supported_premises_from_invalid_reasoning(tmp_path):
    deck = fixture(numeric=False)
    segment_id = id_for(deck, "segment")
    path = tmp_path / "deck.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((30, 30), "Three utilities are paying customers.")
        pdf.new_page()
        pdf.save(path)
    env = tmp_path / ".env"
    env.write_text("OPENROUTER_API_KEY=mock-key\nOPENROUTER_MODEL=deepseek/deepseek-v4.1-flash\n")
    calls = []
    def respond(request):
        data = json.loads(request.content)
        calls.append(data)
        assert data["reasoning"] == {"effort": "none"}
        assert data["model"] == "deepseek/deepseek-v4.1-flash"
        assert data["response_format"]["json_schema"]["name"] == "GroupedAdvisoryReview"
        findings = [{"evidence_id": address.evidence_id, "premise_or_statement_support": "supports",
                     "inference_reasoning": "unsupported" if address.evidence_id == segment_id else None,
                     "reason": "Advisory fixture.", "citations": [1],
                     "source_quotes": [{"slide_number": 1, "text": "Three utilities"}]}
                    for address in deck.evidence_index.values()]
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"findings": findings})}}]})
    with OpenRouterClient(env_path=env, max_retries=0, transport=httpx.MockTransport(respond)) as client:
        verify_grouped_evidence(path, deck, client=client)
        assert not calls
        verification = verify_grouped_evidence(path, deck, advisory=True, client=client)
    assert len(calls) == 1
    assert verification.items[segment_id].reasoning_assessment == "unsupported"
    assert not verification.items[segment_id].eligible
    assert verification.items[id_for(deck, "customers")].eligible


def test_merge_tracks_conflicts_confirmation_precedence_and_originals():
    deck = fixture(numeric=False)
    check = verify_grouped_evidence("unused.pdf", deck)
    form = group_existing_form(ApplicationForm(sector="Retail", company_name="Acme"), source_record_id="form-1")
    snapshot = merge_grouped_profile(form, deck, check)
    inference = flattened(snapshot)["segment"]
    sector = next(slot for slot in snapshot.slots if slot.slot == "sector")
    assert sector.form.value == "Retail" and sector.form_selected
    assert inference.conflict and not inference.eligible
    assert snapshot.original_form == form and snapshot.original_extraction == deck
    actions = bulk_grouped_confirmations(snapshot)
    assert {action.deck_evidence_id for action in actions} == {id_for(deck, "customers"), id_for(deck, "volume")}
    confirmed = merge_grouped_profile(form, deck, check, actions=actions)
    assert flattened(confirmed)["customers"].confirmed and not flattened(confirmed)["segment"].confirmed
    with pytest.raises(ValueError, match="Only an explicit"):
        merge_grouped_profile(form, deck, check, actions=(
            EvidenceAction("use_deck", inference.identity.evidence_id, sector.form.evidence_id),
        ))
    kept = merge_grouped_profile(form, deck, check, actions=(
        EvidenceAction("keep_form", inference.identity.evidence_id, sector.form.evidence_id),
    ))
    assert flattened(kept)["segment"].action.action == "keep_form"
    fresh = fixture("deck-2", numeric=False)
    fresh_profile = merge_grouped_profile(form, fresh, verify_grouped_evidence("unused.pdf", fresh), actions=actions)
    assert not flattened(fresh_profile)["customers"].confirmed


def test_merge_blocks_inference_if_form_withholds_premise_and_explicit_choice_restores_it():
    deck = fixture(numeric=False)
    verification = verify_grouped_evidence("unused.pdf", deck)
    from src.grouped_merge import GroupedApplicationForm, GroupedFormItem

    form = GroupedApplicationForm(source_record_id="form", company_name="Acme", items=[
        GroupedFormItem(group="sector_fit", slot="primary_customers", value="Three hospitals"),
    ])
    merged = merge_grouped_profile(form, deck, verification)
    customer = next(slot for slot in merged.slots if slot.slot == "primary_customers")
    assert verification.items[id_for(deck, "segment")].eligible
    assert not flattened(merged)["segment"].eligible
    action = EvidenceAction("use_deck", id_for(deck, "customers"), customer.form.evidence_id)
    updated = merge_grouped_profile(form, deck, verification, actions=(action,))
    assert flattened(updated)["customers"].confirmed
    assert flattened(updated)["segment"].eligible
    assert updated.original_form.items[0].value == "Three hospitals"

    stale = replace(verification, source_record_id="elsewhere")
    with pytest.raises(ValueError, match="belong"):
        merge_grouped_profile(form, deck, stale)


def test_failed_advisory_preserves_local_reviews(tmp_path):
    deck = fixture(numeric=False)
    path = tmp_path / "deck.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page()
        pdf.save(path)
    env = tmp_path / ".env"
    env.write_text("OPENROUTER_API_KEY=mock-key\nOPENROUTER_MODEL=deepseek/deepseek-v4.1-flash\n")
    with OpenRouterClient(env_path=env, max_retries=0,
                          transport=httpx.MockTransport(lambda _: httpx.Response(503))) as client:
        result = verify_grouped_evidence(path, deck, advisory=True, client=client)
    assert result.advisory_error == "Advisory review unavailable (OpenRouterError)."
    assert result.items[id_for(deck, "segment")].reasoning_assessment == "not_assessed"
    assert result.ocr.status == "not_needed"


@pytest.mark.parametrize(("update", "reason"), [
    ({"sign": "negative"}, "structured sign"),
    ({"currency": "EUR"}, "currency"),
    ({"unit": "customers"}, "unit"),
    ({"reporting_period": "2024"}, "period"),
    ({"evidence_components": ["FY 2025 transaction volume forecast $5M"]}, "forecast"),
])
def test_invalid_numeric_context_is_withheld_even_if_ocr_unavailable(monkeypatch, update, reason):
    deck = fixture()
    raw = deck.extracted.model_dump()
    claim = raw["groups"]["traction"]["items"][0]["numerical_claim"]
    claim["evidence_components"] = ["FY 2025 transaction volume $5M"]
    claim.update(update)
    extracted = GroupedDeckExtraction.model_validate(raw)
    deck = replace(deck, extracted=extracted)

    def unavailable(*args):
        raise OSError("mock unavailable")

    monkeypatch.setattr("src.ocr_evidence._read_pages", unavailable)
    result = verify_grouped_evidence("unused.pdf", deck)
    volume = result.items[id_for(deck, "volume")]
    assert not volume.eligible
    assert any(reason in finding.reason for finding in volume.findings if finding.method == "local_metadata")
    assert not result.items[id_for(deck, "segment")].eligible
    assert result.items[id_for(deck, "pilot")].eligible
