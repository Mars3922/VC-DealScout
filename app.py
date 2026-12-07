"""Local Streamlit entry point for VC DealScout."""

from pathlib import Path

import streamlit as st

from screening_ui import FACTS, load_record, profile_source, render_memo, run_deck_extraction, run_form_screening
from src.llm_client import OpenRouterError
from src.profile_merge import accept_suggestions, merge_profile
from src.schemas import ApplicationForm, ConflictResolution
from v5_ui import render_v5_application, render_v5_replay

ROOT = Path(__file__).resolve().parent
DEMO_RECORD = ROOT / "results/run-035dc8370832/result.json"
FORM_LABELS = {
    "company_name": "Company name", **FACTS, "founding_geography": "Founding geography",
}


def _form() -> ApplicationForm:
    return ApplicationForm.model_validate(st.session_state.get("application_values", {}))


def _profile(form):
    deck = st.session_state.get("application_deck")
    return merge_profile(
        form, deck.extraction.extracted if deck else None, deck_id=deck.run_dir.name if deck else None,
        ocr_findings=deck.ocr.findings if deck else (),
        confirmations=st.session_state.get("confirmations"), resolutions=st.session_state.get("resolutions"),
    )


def _edit(field: str) -> None:
    st.session_state.setdefault("application_values", {})[field] = st.session_state[f"form_{field}"]
    for key in ("confirmations", "resolutions"):
        st.session_state.setdefault(key, {}).pop(field, None)
    st.session_state.pop("application_result", None)


def _accept(field: str | None = None) -> None:
    form = _form()
    updated, accepted = accept_suggestions(form, _profile(form), field=field)
    for name in accepted:
        value = getattr(updated, name)
        st.session_state[f"form_{name}"] = value
        st.session_state.setdefault("application_values", {})[name] = value
        st.session_state.setdefault("resolutions", {}).pop(name, None)
    st.session_state.setdefault("confirmations", {}).update(accepted)
    st.session_state.pop("application_result", None)


def _keep(field: str) -> None:
    row = next(item for item in _profile(_form()) if item.name == field)
    if row.conflict and row.deck_id:
        st.session_state.setdefault("resolutions", {})[field] = ConflictResolution(
            deck_id=row.deck_id, primary_value=getattr(_form(), field).strip(),
        )
    st.session_state.pop("application_result", None)


def _remove_deck() -> None:
    st.session_state.pop("application_deck", None)
    st.session_state.pop("application_deck_label", None)
    st.session_state.pop("application_result", None)


def _application() -> None:
    st.subheader("Application form")
    st.caption("Enter what you know or extract a deck first. Self-reported values are used for initial screening.")
    with st.expander("Upload & Extract", expanded=False):
        uploaded = st.file_uploader(
            "Pitch deck PDF", type=["pdf"],
            help="Use a public or synthetic deck. Extraction sends slide images to OpenRouter.",
        )
        if st.button("Extract deck", disabled=uploaded is None):
            progress = st.progress(0, text="Validating PDF")
            try:
                deck = run_deck_extraction(uploaded.getvalue(), ROOT / "results", progress.progress)
            except (OpenRouterError, ValueError, OSError) as error:
                st.error(str(error) if isinstance(error, (OpenRouterError, ValueError)) else "Could not save the deck.")
            else:
                st.session_state["application_deck"] = deck
                st.session_state["application_deck_label"] = uploaded.name
                st.session_state.pop("application_result", None)
            finally:
                progress.empty()
        if st.session_state.get("application_deck"):
            st.text(f"Active deck: {st.session_state['application_deck_label']}")
            st.button("Remove deck suggestions", on_click=_remove_deck)

    left, right = st.columns(2)
    for name, value in _form():
        if f"form_{name}" not in st.session_state:
            st.session_state[f"form_{name}"] = value
    with left:
        st.markdown("#### Company and market")
        for name in ("company_name", "company_description", "sector", "market_and_geography",
                     "founding_geography", "business_model"):
            widget = st.text_input if name in {"company_name", "sector", "founding_geography"} else st.text_area
            widget(FORM_LABELS[name], key=f"form_{name}", on_change=_edit, args=(name,))
    with right:
        st.markdown("#### Investment details")
        for name in ("round", "traction", "team", "use_of_funds"):
            st.text_area(FORM_LABELS[name], key=f"form_{name}", on_change=_edit, args=(name,))

    form = _form()
    deck = st.session_state.get("application_deck")
    rows = _profile(form)
    if deck:
        st.subheader("Review deck suggestions")
        if deck.ocr.status == "unavailable":
            st.info("Local OCR is unavailable. You can screen this deck with its numerical claims flagged for review.")
        st.button("Accept All Non-conflicting Suggestions", on_click=_accept,
                  disabled=not any(row.deck_value and not row.conflict for row in rows))
        for row in rows:
            if not row.deck_value:
                continue
            with st.expander(FORM_LABELS[row.name], expanded=row.conflict and not row.conflict_resolved):
                st.text(f"Source: {profile_source(row.source, row.confirmed_by_user)}")
                st.text(f"Deck suggestion · slides {', '.join(map(str, row.deck_slides))}")
                st.text(row.deck_value)
                if row.conflict:
                    st.warning("Conflict recorded. The form value remains primary.")
                    st.text(row.value or "Marked not provided")
                    a, b = st.columns(2)
                    a.button("Keep form value", key=f"keep_{row.name}", on_click=_keep, args=(row.name,),
                             disabled=row.conflict_resolved)
                    b.button("Use deck value", key=f"accept_{row.name}", on_click=_accept, args=(row.name,))
                elif not row.confirmed_by_user:
                    st.button("Confirm suggestion", key=f"accept_{row.name}", on_click=_accept, args=(row.name,))
                for finding in row.ocr_findings:
                    claim = deck.extraction.extracted.numerical_claims[finding.claim_index]
                    st.text(f"OCR · {claim.metric} · {claim.source_expression} · {finding.status}")
                    if finding.review_required:
                        st.text(finding.reason)
                if row.manual_numeric_review:
                    st.caption("Image-derived numerical evidence requires manual review.")
    auxiliary = st.checkbox("Include optional LLM slide review (one extra API call)", disabled=deck is None)
    if st.button("Run Screening", type="primary",
                 disabled=not any(row.value for row in rows if row.name != "company_name")):
        st.session_state.pop("application_result", None)
        progress = st.progress(0, text="Preparing merged evidence")
        try:
            st.session_state["application_result"] = run_form_screening(
                form, deck, st.session_state.get("confirmations"), st.session_state.get("resolutions"),
                bool(auxiliary and deck), ROOT / "results", progress.progress,
            )
        except (ValueError, OSError) as error:
            st.error(str(error) if isinstance(error, ValueError) else "Could not save the screening result.")
        finally:
            progress.empty()
    record = st.session_state.get("application_result")
    if record:
        render_memo(record)


def main() -> None:
    st.set_page_config(page_title="VC DealScout", layout="wide")
    st.html((ROOT / "screening_ui.css").read_text(encoding="utf-8"))
    st.title("VC DealScout")
    st.caption("Investment screening · Pitch deck review")
    mode = st.radio("Screening mode", ("Application form", "V5 grouped screening", "Saved demo", "Saved V5 result"), horizontal=True)

    if mode == "Saved demo":
        st.info("Demo mode · Saved Front screening. No API calls are made.")
        try:
            record = load_record(DEMO_RECORD)
        except (OSError, ValueError):
            st.error("The saved Front demo record could not be opened.")
            return
        render_memo(record)
    elif mode == "V5 grouped screening":
        render_v5_application(ROOT / "results")
    elif mode == "Saved V5 result":
        render_v5_replay()
    else:
        _application()
    st.caption("Drafted with assistance from Codex (OpenAI), based on Sijie Ma's direction.")


if __name__ == "__main__":
    main()
