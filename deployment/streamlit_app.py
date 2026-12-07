"""Entrypoint for the private Streamlit Community Cloud app."""

from pathlib import Path
import sys

import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import main
from deployment.hosting import check_ocr_installation, check_slide_limit, cloud_job


if __name__ == "__main__":
    try:
        check_ocr_installation()
    except RuntimeError as error:
        st.error(str(error))
        st.stop()
    main(job=cloud_job, check_deck=check_slide_limit, require_ocr=True)
