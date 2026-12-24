"""Prefill Markdown report generator and post-prefill learning step (Phase 6E)."""

import datetime
import logging
import re
import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from jobagent.prefill.answers import get_country_warning_message, upsert_answer
from jobagent.prefill.fields import OutcomeCategory
from jobagent.prefill.matching import normalize_label
from jobagent.prefill.sensitive import find_country_dependent_terms, is_sensitive_field
from jobagent.prefill.tracking import get_prefill_artifact_dir

logger = logging.getLogger(__name__)

# Display priority order for the report (Section 12.4):
# llm_mapped and ai_draft first, then blank/failed, then filled/already_filled
_REPORT_ORDER: list[OutcomeCategory] = [
    "llm_mapped",
    "ai_draft",
    "blank_sensitive_no_answer",
    "blank_no_answer",
    "blank_low_confidence",
    "blank_ambiguous",
    "blank_unsupported",
    "fill_failed",
    "bank_exact",
    "resume_upload",
    "already_filled",
]


@dataclass
class FieldReportEntry:
    """Outcome record for one form field."""

    field_id: str
    label: str
    field_type: str
    required: bool
    outcome: OutcomeCategory
    note: str = ""
    section_heading: str | None = None


def summarize_outcomes(entries: list[FieldReportEntry]) -> dict[str, int]:
    """Return counts by outcome category."""
    counts = Counter(e.outcome for e in entries)
    return dict(counts)


def render_prefill_report_markdown(
    job_title: str,
    job_company: str,
    apply_link: str,
    platform: str,
    entries: list[FieldReportEntry],
    blocker: str = "none",
    blocker_note: str = "",
    missing_resume: bool = False,
    screenshot_path: str | None = None,
) -> str:
    """Render the Markdown prefill report per Section 12.4."""
    counts = summarize_outcomes(entries)
    lines: list[str] = [
        f"# Prefill Report: {job_title} @ {job_company}",
        "",
        f"- **Platform:** {platform}",
        f"- **Link:** {apply_link}",
        f"- **Status:** `prefill_started` (not submitted — review and submit manually)",
    ]
    if screenshot_path:
        lines.append(f"- **Screenshot:** `{screenshot_path}`")
    if blocker != "none":
        lines.append(f"- **Blocker:** `{blocker}` ({blocker_note})")
    if missing_resume:
        lines.append("- **Warning:** No current resume file found on record.")

    lines.extend(["", "## Outcome Counts", ""])
    if not counts:
        lines.append("_No fields processed._")
    else:
        for cat in _REPORT_ORDER:
            if cat in counts:
                lines.append(f"- **{cat}:** {counts[cat]}")

    order_index = {cat: idx for idx, cat in enumerate(_REPORT_ORDER)}
    sorted_entries = sorted(entries, key=lambda e: order_index.get(e.outcome, 99))

    lines.extend(
        [
            "",
            "## Field Details",
            "",
            "| Outcome | Label | Type | Required | Note |",
            "| --- | --- | --- | --- | --- |",
        ]
    )
    for e in sorted_entries:
        req = "Yes" if e.required else "No"
        safe_label = e.label.replace("|", "\\|")
        safe_note = e.note.replace("|", "\\|")
        lines.append(f"| `{e.outcome}` | {safe_label} | {e.field_type} | {req} | {safe_note} |")

    return "\n".join(lines) + "\n"


def write_prefill_report(
    user_id: uuid.UUID,
    job_id: uuid.UUID | None,
    markdown_content: str,
    output_dir: str | None = None,
) -> Path:
    """Save the Markdown prefill report under OUTPUT_DIR/prefill/<user_id>/."""
    artifact_dir = get_prefill_artifact_dir(user_id, output_dir=output_dir)
    stamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%d_%H%M%S")
    job_tag = str(job_id)[:8] if job_id else "untracked"
    out_path = artifact_dir / f"report_{job_tag}_{stamp}.md"
    out_path.write_text(markdown_content, encoding="utf-8")
    logger.info("Saved prefill report for user %s at %s", user_id, out_path.name)
    return out_path


def _slug_key(label: str) -> str:
    norm = normalize_label(label)
    slug = re.sub(r"\s+", "_", norm).strip("_")
    return slug[:48] or f"learned_{uuid.uuid4().hex[:6]}"


def run_learning_step(
    session: Session,
    user_id: uuid.UUID,
    entries: list[FieldReportEntry],
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> list[str]:
    """Prompt the user to save answers for blank_no_answer / blank_sensitive_no_answer fields.

    Saves to answers_bank with source='learned' and normalized label as pattern.
    Never refills the open form automatically (Section 12.5).
    Returns list of saved keys.
    """
    learnable = [
        e
        for e in entries
        if e.outcome in ("blank_no_answer", "blank_sensitive_no_answer")
        and e.field_type not in ("file", "unsupported")
    ]
    if not learnable:
        return []

    saved_keys: list[str] = []
    output_fn("\n--- Learning New Questions (saved for future runs; type into the open form now if needed) ---")
    for e in learnable:
        ans = input_fn(f"Save an answer for: '{e.label}'? (Enter to skip): ").strip()
        if not ans:
            continue

        proposed_cat = (
            "sensitive"
            if is_sensitive_field(e.label, e.section_heading, e.field_type)
            else "standard"
        )
        cat_in = input_fn(f"  Category [{proposed_cat}] (standard/sensitive, Enter to keep): ").strip().lower()
        category = cat_in if cat_in in ("standard", "sensitive") else proposed_cat

        norm_pat = normalize_label(e.label)
        patterns = [norm_pat] if norm_pat else [e.label.strip()]

        matched_terms = find_country_dependent_terms(patterns)
        if matched_terms:
            output_fn(f"  {get_country_warning_message(matched_terms)}")
            confirm = input_fn("  Save this answer anyway? [y/N]: ").strip().lower()
            if confirm not in ("y", "yes"):
                output_fn("  Skipped.")
                continue

        key = _slug_key(e.label)
        upsert_answer(
            session=session,
            user_id=user_id,
            key=key,
            question_patterns=patterns,
            answer=ans,
            category=category,
            source="learned",
        )
        saved_keys.append(key)
        output_fn(
            f"  Saved '{key}' (category={category}). It will be used next time; "
            "please type it into the open form now if you want to submit."
        )

    return saved_keys
