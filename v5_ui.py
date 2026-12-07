"""Streamlit V5 application and read-only memo replay."""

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
    st.error(str(error) if isinstance(error, OpenRouterError) else "Could not complete this V5 action. Check the input or saved record.")


def render_v5_memo(record):
    decision = record["decision"]
    st.header("Screening memo")
    if record.get("screening_mode") == "preliminary":
        st.info("AI-generated preliminary screen. A human investor should review the evidence and decision.")
    review = record.get("human_review_required", False)
    if decision is None:
        st.warning("Incomplete screening · Human review required")
        st.text("No final verdict is available. Only criteria that passed validation are shown.")
        with st.expander("Preserved evidence and verification"):
            st.json({"profile": record["profile"], "verification": record.get("verification")})
    else:
        st.subheader(f"{_total(decision['total'])}/100 · {_label(decision['verdict'])}")
        if review:
            st.warning("Provisional screening · Human review required")
        else:
            st.caption("Complete screening · Validation passed")
    decision = decision or {}
    for reason in decision.get("override_reasons", ()):
        st.text(reason)
    if decision.get("review_flags"):
        with st.expander("Review flags"):
            for flag in decision["review_flags"]:
                st.text(flag)
    if decision.get("missing_information"):
        st.caption("Missing information is reported separately from the verdict.")
    scoring = record.get("scoring")
    if not scoring:
        _render_v5_performance(record)
        return
    evidence = scoring["evidence"]["eligible"]
    verification = record.get("verification") or {}
    if verification.get("advisory_error"):
        st.warning(verification["advisory_error"])
    slots = record["profile"]["slots"]
    for group, label in CRITERIA.items():
        score = scoring["scores"].get(group)
        if score is None:
            st.caption(f"{label} · Score withheld")
            continue
        with st.expander(f"{label} · {score['score']}/5 · {record['weights'][group]}% weight"):
            st.caption(f"Evidence coverage · {_label(score['coverage'])}")
            if score.get("validation_status") == "provisional":
                st.caption("Provisional criterion · Original wording quarantined")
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
            for gap in decision.get("missing_information", ()):
                if gap == group or gap.startswith(group + "."):
                    st.text("Missing · " + gap)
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
    for stage in record["stages"]:
        metrics = stage.get("metrics") or {}
        st.text(f"{_label(stage['stage'])} · {stage['duration_seconds']:.2f}s"
                + (f" · {metrics.get('input_tokens')} input / {metrics.get('output_tokens')} output tokens"
                   f" · {metrics.get('reasoning_tokens')} reasoning tokens · Cost {metrics.get('cost')}" if metrics else ""))
    total_cost = record["total_api_cost"]
    st.caption(f"Processing time {record['elapsed_seconds']:.2f}s · API cost "
               + (f"${total_cost:.8f}" if total_cost is not None else "unavailable"))


def render_v5_replay():
    upload = st.file_uploader("Saved V5 result", type=["json"], key="v5-replay-file")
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


def render_v5_application(results_dir):
    config = PipelineConfig(results_dir=results_dir)
    state = st.session_state
    actions = state.setdefault("v5_actions", {})
    preliminary = st.checkbox("V6 preliminary screening", key="v6_preliminary", on_change=_invalidate,
                             help="Use warning-based scoring. Deck claims may be unverified and require human review.")
    mode = {"preliminary": True} if preliminary else {}
    with st.expander("Upload & Extract"):
        uploaded = st.file_uploader("Pitch deck PDF", type=["pdf"], key="v5_pdf")
        advisory = st.checkbox("Optional LLM slide review", key="v5_advisory")
        if st.button("Extract deck", key="v5_extract", disabled=uploaded is None):
            progress = st.progress(0, text="Reading PDF")
            try:
                pdf = _stage_pdf(uploaded.getvalue(), results_dir)
                state["v5_deck"] = extract_v5_application_deck(pdf, config, advisory=advisory,
                                                                progress=progress.progress)
                actions.clear()
                _invalidate()
            except (OpenRouterError, ValueError, OSError) as error:
                _show_error(error)
            finally:
                progress.empty()
    deck = state.get("v5_deck")
    if deck:
        st.caption(f"Active deck evidence · {deck.extraction.slide_count} slides")
        if st.button("Remove deck evidence", key="v5_remove"):
            state.pop("v5_deck", None)
            actions.clear()
            _invalidate()
            st.rerun()
    name = st.text_input("Company name", key="v5_company", on_change=_invalidate)
    entries = []
    for group, title in CRITERIA.items():
        with st.expander(title):
            primary = _MAIN_FIELDS[group]
            for slot in (*primary, *sorted(GROUP_SLOTS[group] - set(primary))):
                value = st.text_area(_label(slot), key=f"v5_form_{group}_{slot}", on_change=_invalidate)
                if value.strip():
                    entries.append(GroupedFormItem(group=group, slot=slot, value=value))
    if "v5_form_id" not in state:
        state["v5_form_id"] = "form-" + uuid4().hex
    form = GroupedApplicationForm(source_record_id=state["v5_form_id"], company_name=name, items=entries)
    profile = merge_grouped_profile(form, deck.extraction if deck else None, deck.verification if deck else None,
                                    actions=tuple(actions.values()))
    if deck:
        st.subheader("Review deck evidence")
        bulk = bulk_grouped_confirmations(profile)
        if st.button("Confirm non-conflicting stated evidence", key="v5_bulk", disabled=not bulk):
            _choose(profile, actions, bulk)
            st.rerun()
        for slot in profile.slots:
            if not slot.deck:
                continue
            with st.expander(f"{CRITERIA[slot.group]} · {_label(slot.slot)}"):
                if slot.form:
                    st.text("Self-reported: " + slot.form.value)
                for candidate in slot.deck:
                    key = candidate.identity.evidence_id
                    form_id = slot.form.evidence_id if slot.form else None
                    st.text(("Inferred: " if candidate.item.basis == "inferred" else "Stated: ")
                            + candidate.item.statement)
                    st.caption("Slides " + ", ".join(map(str, candidate.identity.source.slide_numbers)))
                    if candidate.item.basis == "inferred":
                        st.text(candidate.item.rationale)
                    if candidate.confirmed:
                        st.caption("Human-confirmed")
                    if candidate.conflict:
                        st.caption("Form and deck differ")
                        if st.button("Keep form value", key=f"v5_keep_{key}", disabled=bool(candidate.action)):
                            _choose(profile, actions, (EvidenceAction("keep_form", key, form_id),))
                            st.rerun()
                        if candidate.item.basis == "explicit" and candidate.review.eligible:
                            if st.button("Use stated deck value", key=f"v5_use_{key}", disabled=candidate.confirmed):
                                _choose(profile, actions, (EvidenceAction("use_deck", key, form_id),))
                                st.rerun()
                    elif candidate.eligible and not candidate.confirmed:
                        if st.button("Confirm evidence", key=f"v5_confirm_{key}"):
                            _choose(profile, actions, (EvidenceAction("confirm", key, form_id),))
                            st.rerun()
    if st.button("Run V5 screening", type="primary", disabled=not any(s.form_selected or s.deck for s in profile.slots)):
        _invalidate()
        bar = st.progress(0, text="Preparing merged evidence")
        try:
            result = run_v5_screening(form, deck, config, actions=tuple(actions.values()), progress=bar.progress, **mode)
            state["v5_result"] = (result.run_dir / "result.json").read_bytes()
        except (OpenRouterError, ValueError, OSError) as error:
            _show_error(error)
        finally:
            bar.empty()
    if result_bytes := state.get("v5_result"):
        render_v5_memo(load_v5_record(result_bytes))
        st.download_button("Download V5 result", result_bytes, "dealscout-v5.json", "application/json")
