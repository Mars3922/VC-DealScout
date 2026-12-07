"""Community Cloud process limits and short-lived job storage."""

from contextlib import contextmanager
from importlib.util import find_spec
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import Lock

import pymupdf
import streamlit as st

from src.ocr_evidence import _MODELS
from src.pipeline import PipelineConfig

_job_lock = Lock()


def check_ocr_installation() -> None:
    rapidocr = find_spec("rapidocr")
    if (not rapidocr or not rapidocr.origin or not find_spec("onnxruntime") or not find_spec("cv2")
            or not all((Path(rapidocr.origin).parent / "models" / name).is_file() for name in _MODELS)):
        raise RuntimeError("Required OCR packages or bundled model files are missing.")


def check_slide_limit(pdf: Path) -> None:
    """Apply the existing extraction limit before allocating rendered images."""
    with pymupdf.open(pdf) as document:
        if document.page_count > 32:
            raise ValueError("The deck exceeds the 32-slide limit.")


@contextmanager
def cloud_job(_local_config: PipelineConfig):
    """Keep credentials, uploads, and raw run artifacts in one disposable directory."""
    if not _job_lock.acquire(blocking=False):
        raise ValueError("Another screening operation is running. Please try again when it finishes.")
    try:
        with TemporaryDirectory(prefix="dealscout-") as directory:
            root = Path(directory)
            cfg = PipelineConfig(results_dir=root / "results", env_path=root / ".env")
            try:
                key = st.secrets["OPENROUTER_API_KEY"]
                model = st.secrets["OPENROUTER_MODEL"]
            except (KeyError, FileNotFoundError) as exc:
                raise ValueError("Live screening secrets have not been configured.") from exc
            if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", key) or model != cfg.model_id:
                raise ValueError("Live screening secrets are invalid or use a different model.")
            fd = os.open(cfg.env_path, os.O_WRONLY | os.O_EXCL | os.O_CREAT, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(f"OPENROUTER_API_KEY={key}\nOPENROUTER_MODEL={model}\n")
            yield cfg
    finally:
        _job_lock.release()
