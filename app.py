"""Local Streamlit entry point for VC DealScout."""

from pathlib import Path

import streamlit as st

from screening_ui import load_record, render_memo, run_upload

ROOT = Path(__file__).resolve().parent
DEMO_RECORD = ROOT / "results/run-035dc8370832/result.json"


def main() -> None:
    st.set_page_config(page_title="VC DealScout", layout="wide")
    st.html((ROOT / "screening_ui.css").read_text(encoding="utf-8"))
    st.title("VC DealScout")
    st.caption("Investment screening · Pitch deck review")
    mode = st.radio("Screening mode", ("Saved demo", "Upload a deck"), horizontal=True)

    if mode == "Saved demo":
        st.info("Demo mode · Saved Front screening. No API calls are made.")
        try:
            record = load_record(DEMO_RECORD)
        except (OSError, ValueError):
            st.error("The saved Front demo record could not be opened.")
            return
    else:
        uploaded = st.file_uploader(
            "Pitch deck PDF", type=["pdf"],
            help="Use a public or synthetic deck. Screening sends selected deck content to OpenRouter.",
        )
        if st.button("Run Screening", type="primary", disabled=uploaded is None):
            st.session_state.pop("screening_record", None)
            progress = st.progress(0, text="Validating PDF")
            try:
                record = run_upload(uploaded.getvalue(), ROOT / "results", progress.progress)
            except ValueError as error:
                st.error(str(error))
            except OSError:
                st.error("The screening could not be saved locally.")
            else:
                st.session_state["screening_record"] = (uploaded.file_id, record)
            finally:
                progress.empty()
        cached = st.session_state.get("screening_record")
        if uploaded is None or cached is None or cached[0] != uploaded.file_id:
            return
        record = cached[1]

    render_memo(record)
    st.caption("Drafted with assistance from Codex (OpenAI), based on Sijie Ma's direction.")


if __name__ == "__main__":
    main()
