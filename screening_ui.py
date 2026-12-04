"""UI adapters for saved screening records and the existing pipeline."""

from dataclasses import dataclass
from html import escape
import json
from pathlib import Path
import re
from textwrap import shorten
from uuid import uuid4

import httpx
import pymupdf
import streamlit as st

from src.pipeline import PipelineConfig, extract_for_application, run_application_screening, run_screening

FACTS = {
    "company_description": "Company description", "sector": "Sector",
    "market_and_geography": "Market and geography", "business_model": "Business model",
    "traction": "Traction", "team": "Team", "round": "Round", "use_of_funds": "Use of funds",
}
CRITERIA = {
    "sector_fit": "Sector fit", "stage_and_round": "Stage and round", "traction": "Traction",
    "team": "Team", "market_focus": "Market focus",
}
VERDICTS = {"advance": "Advance", "ask_for_more": "Ask for more", "pass": "Pass"}
STATUSES = {
    "not_in_deck": "Missing", "missing": "Missing", "unresolved": "Unresolved",
    "partially_supported": "Partial support", "unsupported": "Unsupported",
    "contradictory_evidence": "Contradictory", "model_supported": "Model-supported",
    "pending": "Pending", "supported": "Supported",
}
_STAGES = {
    "DeckFacts": (22, "Information extraction", "Preparing cited slides for verification"),
    "StructuredDeckExtraction": (22, "Extracting deck facts", "Saving original extraction"),
    "ModelReview": (50, "Evidence verification", "Preparing scoring evidence"),
    "ProposedScores": (79, "Investment scoring", "Validating scores and applying decision rules"),
}
_COMPANY = re.compile(
    r"^([\w&][\w &'’.\-]{0,48}?)\s+(?:provides|offers|develops|builds|is|helps|sells)\b"
)


@dataclass(frozen=True, slots=True)
class ScreeningRecord:
    data: dict
    raw: bytes
    weights: dict[str, int]
    title: str


def load_record(path: Path) -> ScreeningRecord:
    raw = path.read_bytes()
    data = json.loads(raw)
    if not isinstance(data, dict) or "assessment_completeness" not in data:
        raise ValueError("The saved JSON is not a screening result.")
    rubric = json.loads(path.with_name("rubric.json").read_bytes())
    config = json.loads(path.with_name("configuration.json").read_bytes())
    weights = {name: item["weight_percent"] for name, item in rubric["criteria"].items()}
    facts = (data.get("extraction") or {}).get("facts", {})
    company = facts.get("company_description", {}).get("value") or ""
    match = _COMPANY.match(company)
    candidate = match.group(1).strip() if match else ""
    title = candidate if candidate and candidate.casefold() not in {"it", "the company", "the startup"} else (
        f"Screening memo · {Path(config['source_pdf']).stem}"
    )
    if "profile" in data:
        title = next((row["value"] for row in data["profile"] if row["name"] == "company_name" and row["value"]),
                     "Application screening")
    return ScreeningRecord(data, raw, weights, title)


class _ProgressTransport(httpx.HTTPTransport):
    def __init__(self, progress):
        super().__init__(retries=0, trust_env=False)
        self.progress = progress

    def handle_request(self, request):
        name = json.loads(request.content)["response_format"]["json_schema"]["name"]
        percent, label, following = _STAGES[name]
        self.progress(percent, text=label)
        response = super().handle_request(request)
        response.read()
        if response.is_success:
            self.progress(percent + 12, text=following)
        return response


def run_upload(content: bytes, results_dir: Path, progress) -> ScreeningRecord:
    """Stage a PDF privately and adapt backend request milestones for Streamlit."""
    path = _stage_pdf(content, results_dir)
    progress(10, text="Processing PDF slides")
    result = run_screening(path, PipelineConfig(results_dir=results_dir), transport=_ProgressTransport(progress))
    progress(100, text="Screening result saved")
    return load_record(result.run_dir / "result.json")


def _stage_pdf(content: bytes, results_dir: Path) -> Path:
    try:
        with pymupdf.open(stream=content, filetype="pdf") as document:
            if not document.is_pdf or document.needs_pass or document.is_repaired or not document.page_count:
                raise ValueError("Upload a readable, nonempty PDF without a password.")
    except (RuntimeError, ValueError):
        raise ValueError("Upload a readable, nonempty PDF without a password.") from None

    uploads = results_dir / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    path = uploads / f"deck-{uuid4().hex}.pdf"
    with path.open("xb") as stream:
        stream.write(content)
    return path


def run_deck_extraction(content: bytes, results_dir: Path, progress):
    path = _stage_pdf(content, results_dir)
    progress(10, text="Rendering PDF slides")
    return extract_for_application(
        path, PipelineConfig(results_dir=results_dir), transport=_ProgressTransport(progress), progress=progress,
    )


def run_form_screening(form, deck, confirmations, resolutions, auxiliary, results_dir, progress):
    result = run_application_screening(
        form, deck, PipelineConfig(results_dir=results_dir), confirmations=confirmations,
        resolutions=resolutions, auxiliary=auxiliary, transport=_ProgressTransport(progress),
    )
    progress(100, text="Screening result saved")
    return load_record(result.run_dir / "result.json")


def profile_source(source: str, confirmed: bool) -> str:
    if confirmed:
        return "Self-reported · user-confirmed" if source == "application_form" else "User-confirmed deck value"
    return {"missing": "Missing", "application_form": "Self-reported",
            "pitch_deck": "AI-extracted · provisional"}.get(source, "Unavailable")


def _slide_label(numbers) -> str:
    return "Slides " + ", ".join(map(str, numbers)) if numbers else "No citation"


def _label(text: str | None) -> str:
    return STATUSES.get(text, text.replace("_", " ").capitalize() if text else "Unavailable")


def _total(value) -> str:
    if isinstance(value, dict):
        return f"{value['numerator'] / value['denominator']:.2f}"
    return str(value) if value is not None else "—"


def _memo_html(record: ScreeningRecord) -> str:
    result = record.data
    facts = (result.get("extraction") or {}).get("facts", {})
    verification = {item["field"]: item for item in (result.get("verification") or {}).get("fields", [])}
    scoring = result.get("scoring") or {}
    scores = scoring.get("scores", {})
    profile = {item["name"]: item for item in result.get("profile", [])}
    score_evidence = {item["evidence_id"]: item for item in (scoring.get("evidence") or {}).get("eligible", [])}
    decision = result.get("decision") or {}
    limited = result.get("assessment_completeness") != "complete"
    human_review = result.get("human_review_required", True)
    verdict = VERDICTS.get(decision.get("verdict"), "Unavailable")
    verdict_text = f"Provisional {verdict.lower()}" if decision and (limited or human_review) else verdict
    if result.get("failure"):
        verdict_text = "No verdict"
    fact_rows = []
    for name, label in FACTS.items():
        item = facts.get(name, {})
        evidence = item.get("evidence", {})
        findings = verification.get(name, {})
        value = item.get("value")
        fallback = "Not in deck" if evidence.get("status") == "not_in_deck" else "Unavailable"
        status = _label(findings.get("status") or evidence.get("status"))
        if findings.get("please_verify") or evidence.get("please_verify"):
            status += " · manual review"
        references = _slide_label(evidence.get("slide_numbers"))
        if name in profile:
            row = profile[name]
            value, fallback = row["value"], "Not provided"
            status = profile_source(row["source"], row["confirmed_by_user"])
            if row["manual_numeric_review"] or (row["supporting_slides"] and any(
                item["review_required"] for item in row["ocr_findings"]
            )):
                status += " · manual review"
            references = _slide_label(row["supporting_slides"])
            if row["source"] == "application_form" or row["confirmed_by_user"]:
                references = "Application form" + (f" · {references}" if row["supporting_slides"] else "")
        fact_rows.append(
            f'<div class="memo-fact"><b>{label}</b><span>{escape(shorten(value, width=190, placeholder="…") if value else fallback)}</span>'
            f'<small>{escape(references)} · {escape(status)}</small></div>'
        )
    score_rows = []
    for name, label in CRITERIA.items():
        item = scores.get(name, {})
        weight = record.weights.get(name, "—")
        reason = item.get("reason") or "Unavailable"
        form_fields = [score_evidence[key]["form_field"].replace("_", " ")
                       for key in item.get("evidence_ids", ())
                       if (score_evidence.get(key) or {}).get("form_field")]
        references = _slide_label(item.get("slide_numbers"))
        if form_fields:
            scopes = ", ".join(form_fields)
            references = f"Application form · {scopes}" + (f" · {references}" if item.get("slide_numbers") else "")
        score_rows.append(
            f'<tr><td><b>{label}</b><small>{escape(str(weight))}% weight</small></td>'
            f'<td class="score-number">{escape(str(item.get("score", "—")))}<small>/ 5</small></td>'
            f'<td>{escape(shorten(reason, width=190, placeholder="…"))}<small>{escape(references)}'
            f' · {escape(_label(item.get("evidence_status")))}</small></td></tr>'
        )
    complete = {"complete": "Complete", "evidence_limited": "Evidence limited", "failed": "Failed"}
    missing = decision.get("missing_information") or (result.get("scoring_evidence") or {}).get("missing_facts") or []
    disputed = [name for name, item in verification.items() if item.get("status") in {
        "unsupported", "unresolved", "partially_supported", "contradictory_evidence",
    }]
    disputed.extend(name for name, row in profile.items()
                    if row["conflict"] and not row["conflict_resolved"]
                    or row["manual_numeric_review"]
                    or (row["supporting_slides"] and any(item["review_required"] for item in row["ocr_findings"])))
    missing_text = ", ".join(FACTS.get(name, CRITERIA.get(name, name.replace("_", " ").capitalize()))
                             for name in missing)
    disputed_text = ", ".join(FACTS[name] for name in disputed if name in FACTS)
    notes = []
    if missing_text:
        notes.append(f"<b>Missing</b> {escape(missing_text)}")
    if disputed_text:
        notes.append(f"<b>Verification gaps</b> {escape(disputed_text)}")
    if limited and decision:
        notes.append("Evidence gaps limit this verdict. Review the underlying claims before acting.")
    elif human_review and decision:
        notes.append("Review flagged evidence before acting on this verdict.")
    notes_html = "".join(f"<div>{note}</div>" for note in notes)
    return f"""
<article class="screening-memo" aria-label="Screening memo">
  <header class="memo-header">
    <div><div class="memo-kicker">Screening memo</div><h2>{escape(record.title)}</h2></div>
    <div class="memo-outcome">
      <div><strong>{escape(_total(decision.get('total')))}</strong><span> / 100</span></div>
      <div class="memo-verdict">{escape(verdict_text)}</div>
    </div>
  </header>
  <div class="memo-status"><span>{escape(complete.get(result.get('assessment_completeness'), 'Unknown completeness'))}</span>
  <span>{'Human review required' if human_review else 'No automated review flags'}</span></div>
  <div class="memo-grid">
    <section><h3>{'Merged profile' if profile else 'Deck facts'}</h3>{''.join(fact_rows)}</section>
    <section><h3>Investment criteria</h3>
      <table><thead><tr><th>Criterion</th><th>Score</th><th>Rationale and evidence</th></tr></thead>
      <tbody>{''.join(score_rows)}</tbody></table>
      {f'<div class="memo-notes">{notes_html}</div>' if notes else ''}
    </section>
  </div>
</article>
"""


def render_memo(record: ScreeningRecord) -> None:
    data = record.data
    failure = data.get("failure")
    if failure:
        st.error(f"Screening stopped during {_label(failure.get('stage')).lower()}. "
                 f"{failure.get('message', 'This run did not complete.')}")
    elif not data.get("decision"):
        st.warning("This run contains partial results. A screening verdict is unavailable.")
    st.html(_memo_html(record))
    calls = [stage for stage in data.get("stages", []) if stage.get("api_attempted")]
    metrics = [stage.get("metrics") or {} for stage in calls]
    tokens_known = bool(metrics) and all(row.get("input_tokens") is not None
                                         and row.get("output_tokens") is not None for row in metrics)
    token_text = (f"{sum(row['input_tokens'] for row in metrics):,} in / "
                  f"{sum(row['output_tokens'] for row in metrics):,} out") if tokens_known else "Unavailable"
    cost = data.get("total_api_cost")
    cost_text = f"${cost:.6f}" if cost is not None else "Unavailable"
    seconds = data.get("elapsed_seconds")
    columns = st.columns(3)
    columns[0].metric("Reported API cost", cost_text)
    columns[1].metric("Tokens", token_text)
    columns[2].metric("Execution time", f"{seconds:.2f} s" if seconds is not None else "Unavailable")
    if data.get("deck"):
        st.caption("Execution time covers this screening action. API cost and tokens include its saved extraction.")

    with st.expander("Verification and scoring evidence"):
        decision = data.get("decision") or {}
        for reason in decision.get("override_reasons", []):
            st.text(reason)
        for flag in decision.get("review_flags", []):
            st.text(flag)
        for name, score in (data.get("scoring") or {}).get("scores", {}).items():
            st.text(f"{CRITERIA.get(name, 'Criterion')} · {score['reason']}")
        for row in (data.get("verification") or {}).get("fields", []):
            st.markdown(f"**{FACTS.get(row['field'], 'Field')} · {_label(row['status'])}**")
            finding = row.get("model_finding") or {}
            if finding.get("supporting_evidence"):
                st.text(finding["supporting_evidence"])
            for issue in dict.fromkeys(row.get("unresolved", []) + row.get("discrepancies", [])):
                st.text(issue)
            if finding.get("suggested_correction"):
                st.text("Suggested correction · " + finding["suggested_correction"])
        st.json(data.get("scoring_evidence") or {}, expanded=False)
        if "profile" in data:
            if data.get("auxiliary_failure"):
                st.text(data["auxiliary_failure"])
            st.json(data["profile"], expanded=False)
            st.json(data.get("auxiliary_review") or {}, expanded=False)
    with st.expander("Original extraction and request metrics"):
        st.json(data.get("extraction") or (data.get("deck") or {}).get("extraction") or {}, expanded=False)
        st.json(data.get("stages") or [], expanded=False)
    st.download_button(
        "Download screening JSON", data=record.raw, file_name="dealscout-screening.json",
        mime="application/json", on_click="ignore",
    )
