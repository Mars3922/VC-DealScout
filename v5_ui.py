"""Streamlit V5 application and read-only memo replay."""

from contextlib import nullcontext
import re
from uuid import uuid4

import streamlit as st

from screening_ui import CRITERIA, _stage_pdf, _total
from src.grouped_evidence import GROUP_SLOTS
from src.grouped_merge import (
    EvidenceAction, GroupedApplicationForm, GroupedFormItem, bulk_grouped_confirmations, merge_grouped_profile,
)
from src.llm_client import OpenRouterError
from src.pipeline import PipelineConfig
from src.v5_pipeline import extract_v5_application_deck, load_v5_record, run_v5_screening

_MAIN_FIELDS = {
    "sector_fit": ("company_activity", "sector", "product", "primary_customers", "monetization"),
    "stage_and_round": ("current_round", "product_status", "use_of_funds"),
    "traction": ("revenue", "transaction_volume", "active_users", "cumulative_users", "growth", "retention",
                 "customer_adoption", "other_traction"),
    "team": ("founders", "experience", "track_record"),
    "market_focus": ("target_market", "market_priority"),
}


def _label(name):
    return name.replace("_", " ").capitalize()


def _show_error(error):
    st.error(str(error) if isinstance(error, OpenRouterError) else "Could not complete this action. Check the input or saved record.")


def _memo_company(profile):
    name = (profile.get("original_form") or {}).get("company_name")
    if name and name.strip():
        return name.strip()
    extracted = (profile.get("original_extraction") or {}).get("extracted") or {}
    return (extracted.get("company_name") or {}).get("value") or "Screening memo"


def _score_summary(scoring, weights):
    with st.container(gap=None):
        label_col, bar_col, score_col, weight_col = st.columns([2, 3, 1, 1], gap="small")
        label_col.caption("Criterion")
        score_col.caption("Score")
        weight_col.caption("Weight")
        for group, label in CRITERIA.items():
            label_col, bar_col, score_col, weight_col = st.columns(
                [2, 3, 1, 1], gap="small", vertical_alignment="center"
            )
            label_col.text(label)
            score = scoring["scores"].get(group)
            if score is not None:
                bar_col.progress(score["score"] / 5)
                score_col.text(f"{score['score']}/5")
            else:
                score_col.text("Withheld")
            weight_col.text(f"{weights[group]}%")


def render_v5_memo(record):
    decision = record["decision"]
    scoring = record.get("scoring")
    preliminary = record.get("screening_mode") == "preliminary"
    company = _memo_company(record["profile"])
    with st.container(border=True, gap="small"):
        company_col, outcome_col = st.columns([3, 2], vertical_alignment="center")
        if company != "Screening memo":
            company_col.caption("Screening memo")
        with company_col:
            st.header(re.sub(r"([\\`*_{}\[\]<>#|!])", r"\\\1", company))
        if decision is None:
            outcome_col.subheader("No recommendation")
        else:
            outcome_col.caption("Score and recommendation")
            outcome_col.subheader(f"{_total(decision['total'])}/100 · {_label(decision['verdict'])}")
        if decision is None:
            st.warning("Incomplete screening · Human review required")
        elif preliminary or record.get("human_review_required"):
            st.warning("Human review required. This AI-generated preliminary assessment may rely on unverified evidence.")
        if scoring:
            _score_summary(scoring, record["weights"])

    if decision is None:
        st.caption("Only criteria that passed validation are available.")
        with st.expander("Preserved evidence and verification"):
            st.json({"profile": record["profile"], "verification": record.get("verification")})

    decision = decision or {}
    for reason in decision.get("override_reasons", ()):
        if reason.startswith("Sector fit scored") and scoring:
            sector = scoring["scores"]["sector_fit"]["score"]
            st.caption(f"Sector fit scored {sector}/5. The rubric requires a Pass when sector fit is 0 or 1, regardless of the total score.")
        else:
            st.caption(reason)
    if decision.get("review_flags"):
        with st.expander("Review flags"):
            for flag in decision["review_flags"]:
                st.text(flag)
    if decision.get("missing_information"):
        with st.expander("Missing information"):
            for gap in decision["missing_information"]:
                st.text(gap)
    if not scoring:
        _render_v5_performance(record)
        return
    evidence = scoring["evidence"]["eligible"]
    verification = record.get("verification") or {}
    if verification.get("advisory_error"):
        st.caption(verification["advisory_error"])
    slots = record["profile"]["slots"]
    for group, label in CRITERIA.items():
        score = scoring["scores"].get(group)
        if score is None:
            continue
        with st.expander(f"{label} · Rationale and evidence"):
            st.caption(f"Evidence coverage · {_label(score['coverage'])}")
            st.text(score["rationale"])
            for key in score["evidence_ids"]:
                item = evidence[key]
                source = score["sources"][key]
                basis = "Inferred from deck" if item["basis"] == "inferred" else (
                    "Self-reported form" if source["kind"] == "application_form" else "Stated in deck")
                refs = sorted(set(source["slides"]) | set(source["numerical_slides"]))
                suffix = f" · Slides {', '.join(map(str, refs))}" if refs else f" · Form field: {_label(source['slot'])}"
                st.text(basis + suffix + (" · Human-confirmed" if source["human_confirmed"] else ""))
                st.text(item["statement"])
                if item["inference_rationale"]:
                    st.text("Reasoning: " + item["inference_rationale"])
                finding = verification.get("items", {}).get(key, {})
                if not finding.get("findings"):
                    st.caption("No source verification recorded." if source["kind"] == "pitch_deck"
                               else "Self-reported, with no independent verification.")
                for observation in finding.get("findings", ()):
                    st.text(f"{observation['method'].upper()} · {_label(observation['outcome'])}: {observation['reason']}")
                if item["basis"] == "inferred":
                    st.caption("Inference assessment · " + _label(finding.get("reasoning_assessment", "not_assessed")))
            for slot in slots:
                if slot["group"] == group:
                    for item in slot["deck"]:
                        if not item["eligible"]:
                            st.text("Withheld · " + item["item"]["statement"])
                            if item.get("held_reason"):
                                st.text(item["held_reason"])
                    for item in slot["deck"]:
                        identity = item["identity"]["evidence_id"]
                        if item["eligible"] and identity in record["scoring"]["evidence"]["excluded"]:
                            st.text("Excluded · " + item["item"]["statement"])
                            st.text(record["scoring"]["evidence"]["excluded"][identity])
    st.caption("OCR corroboration indicates a match in the cited material. It does not establish factual truth.")
    _render_v5_performance(record)


def _render_v5_performance(record):
    total_cost = record["total_api_cost"]
    st.caption(f"Processing time {record['elapsed_seconds']:.2f}s · API cost "
               + (f"${total_cost:.8f}" if total_cost is not None else "unavailable"))
    with st.expander("Processing details"):
        for stage in record["stages"]:
            metrics = stage.get("metrics") or {}
            st.text(f"{_label(stage['stage'])} · {stage['duration_seconds']:.2f}s"
                    + (f" · {metrics.get('input_tokens')} input / {metrics.get('output_tokens')} output tokens"
                       f" · {metrics.get('reasoning_tokens')} reasoning tokens · Cost {metrics.get('cost')}" if metrics else ""))


def render_v5_replay():
    st.caption("Open a previously downloaded screening result. Replay makes no API calls.")
    upload = st.file_uploader("Screening result JSON", type=["json"], key="v5-replay-file")
    if upload:
        try:
            render_v5_memo(load_v5_record(upload.getvalue()))
        except (ValueError, KeyError, TypeError) as error:
            _show_error(error)


def _invalidate():
    st.session_state.pop("v5_result", None)


def _choose(profile, actions, new):
    """Replace a slot's active selection while keeping other slot actions."""
    for action in new:
        if action.action == "use_deck":
            slot = next(slot for slot in profile.slots if any(
                item.identity.evidence_id == action.deck_evidence_id for item in slot.deck))
            for item in slot.deck:
                actions.pop(item.identity.evidence_id, None)
        actions[action.deck_evidence_id] = action
    _invalidate()


def _manual_fields(group):
    primary = _MAIN_FIELDS[group]
    for slot in (*primary, *sorted(GROUP_SLOTS[group] - set(primary))):
        st.text_area(_label(slot), key=f"v5_form_{group}_{slot}", on_change=_invalidate)


def _review_item(candidate, slot, profile, actions):
    key = candidate.identity.evidence_id
    form_id = slot.form.evidence_id if slot.form else None
    refs = set(candidate.identity.source.slide_numbers)
    if candidate.identity.numerical_source:
        refs.update(candidate.identity.numerical_source.slide_numbers)
    basis = "Inferred" if candidate.item.basis == "inferred" else "Deck statement"
    statuses = [f"{item.method.upper()} {_label(item.outcome).lower()}" for item in candidate.review.findings]
    if not statuses:
        statuses = ["Verification not recorded"]
    if candidate.confirmed:
        statuses.append("Human-confirmed")
    if candidate.conflict and not candidate.action:
        statuses.append("Conflicts with manual entry")
    content, controls = st.columns([4, 1.5], gap="small", vertical_alignment="center")
    with content:
        st.text(candidate.item.statement)
        st.caption(" · ".join((basis, "Slides " + ", ".join(map(str, sorted(refs))), *statuses)))
        if candidate.held_reason:
            st.caption(candidate.held_reason)
    with controls:
        if candidate.conflict:
            if st.button("Keep manual value", key=f"v5_keep_{key}", disabled=bool(candidate.action)):
                _choose(profile, actions, (EvidenceAction("keep_form", key, form_id),))
                st.rerun()
            if candidate.item.basis == "explicit" and candidate.review.eligible:
                if st.button("Use deck value", key=f"v5_use_{key}", disabled=candidate.confirmed):
                    _choose(profile, actions, (EvidenceAction("use_deck", key, form_id),))
                    st.rerun()
        elif candidate.eligible and not candidate.confirmed:
            if st.button("Confirm evidence", key=f"v5_confirm_{key}"):
                _choose(profile, actions, (EvidenceAction("confirm", key, form_id),))
                st.rerun()


def render_v5_application(results_dir, *, job=nullcontext, check_deck=None, require_ocr=False):
    config = PipelineConfig(results_dir=results_dir)
    state = st.session_state
    actions = state.setdefault("v5_actions", {})
    st.caption("Upload → Review → Screen · You can also enter evidence manually.")
    with st.expander("Upload & Extract", expanded=True):
        uploaded = st.file_uploader("Pitch deck PDF", type=["pdf"], key="v5_pdf")
        st.caption("Maximum 32 slides per deck.")
        extract = st.button("Extract deck", key="v5_extract", disabled=uploaded is None)
    with st.expander("Advanced settings"):
        advisory = st.checkbox("Optional LLM slide review", value=False, key="v5_advisory",
                               help="Adds a separate API call during deck extraction.")
    if extract:
        progress = st.progress(0, text="Reading PDF")
        try:
            with job(config) as active:
                pdf = _stage_pdf(uploaded.getvalue(), active.results_dir)
                if check_deck:
                    check_deck(pdf)
                deck = extract_v5_application_deck(pdf, active, advisory=advisory, progress=progress.progress)
                if require_ocr and deck.verification.ocr.status == "unavailable":
                    raise ValueError("OCR could not run on this host.")
            state["v5_deck"] = deck
            actions.clear()
            _invalidate()
        except (OpenRouterError, ValueError, OSError) as error:
            _show_error(error)
        finally:
            progress.empty()

    deck = state.get("v5_deck")
    if deck:
        info, remove = st.columns([3, 1], vertical_alignment="center")
        info.caption(f"Active deck evidence · {deck.extraction.slide_count} slides")
        if remove.button("Remove deck evidence", key="v5_remove"):
            state.pop("v5_deck", None)
            actions.clear()
            _invalidate()
            st.rerun()
    name = st.text_input("Company name", key="v5_company", on_change=_invalidate)
    entries = [
        GroupedFormItem(group=group, slot=slot, value=value)
        for group, slots in GROUP_SLOTS.items() for slot in sorted(slots)
        if (value := state.get(f"v5_form_{group}_{slot}", "")).strip()
    ]
    if "v5_form_id" not in state:
        state["v5_form_id"] = "form-" + uuid4().hex
    form = GroupedApplicationForm(source_record_id=state["v5_form_id"], company_name=name, items=entries)
    profile = merge_grouped_profile(form, deck.extraction if deck else None, deck.verification if deck else None,
                                    actions=tuple(actions.values()))
    if deck:
        st.subheader("Review deck evidence")
        st.caption("Confirmation is optional. You can screen with unconfirmed evidence.")
        bulk = bulk_grouped_confirmations(profile)
        if st.button("Confirm non-conflicting stated evidence", key="v5_bulk", disabled=not bulk):
            _choose(profile, actions, bulk)
            st.rerun()

    for group, title in CRITERIA.items():
        deck_slots = [slot for slot in profile.slots if slot.group == group and slot.deck]
        label = f"{title} · {sum(len(slot.deck) for slot in deck_slots)} deck items" if deck_slots else title
        with st.expander(label):
            if deck_slots:
                with st.popover("Add or edit manual evidence"):
                    _manual_fields(group)
                with st.container(gap="small"):
                    for slot in deck_slots:
                        for candidate in slot.deck:
                            _review_item(candidate, slot, profile, actions)
            else:
                _manual_fields(group)

    if st.button("Run screening", type="primary", disabled=not any(s.form_selected or s.deck for s in profile.slots)):
        _invalidate()
        bar = st.progress(0, text="Preparing merged evidence")
        try:
            with job(config) as active:
                result = run_v5_screening(form, deck, active, actions=tuple(actions.values()),
                                          progress=bar.progress, preliminary=True)
                state["v5_result"] = (result.run_dir / "result.json").read_bytes()
        except (OpenRouterError, ValueError, OSError) as error:
            _show_error(error)
        finally:
            bar.empty()
    if result_bytes := state.get("v5_result"):
        render_v5_memo(load_v5_record(result_bytes))
        st.download_button("Download result", result_bytes, "dealscout-result.json", "application/json")
