"""Self-contained HTML cheat sheet generator for unsupported platforms (Phase 6A)."""

import datetime
import html
import logging
import uuid
import webbrowser
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from jobagent.db.models import AnswersBank, Job, JobDetail, JobSource, ResumeFile
from jobagent.excel import pick_best_and_other_links
from jobagent.prefill.answers import list_answers
from jobagent.prefill.tracking import (
    cleanup_old_prefill_artifacts,
    get_prefill_artifact_dir,
)

logger = logging.getLogger(__name__)


def _resolve_job_apply_link(
    session: Session, user_id: uuid.UUID, job: Job
) -> str:
    """Resolve best apply link for a job: final_link first, then source priority."""
    detail = session.scalar(
        select(JobDetail).where(
            JobDetail.user_id == user_id,
            JobDetail.job_id == job.id,
        )
    )
    if detail and detail.final_link:
        return detail.final_link

    sources = session.scalars(
        select(JobSource).where(
            JobSource.user_id == user_id,
            JobSource.job_id == job.id,
        )
    ).all()
    sources_list = [
        {
            "source": s.source,
            "link_clean": s.link_clean,
            "link_original": s.link_original,
        }
        for s in sources
    ]
    best_link, _ = pick_best_and_other_links(sources_list)
    return best_link or ""


def render_cheat_sheet_html(
    title: str,
    company: str,
    apply_link: str,
    answers_grouped: dict[str, list[AnswersBank]],
    resume_path: str | None,
) -> str:
    """Render a self-contained HTML cheat sheet with all values properly escaped.

    No external resources, no scripts.
    """
    esc_title = html.escape(title or "(no title)")
    esc_company = html.escape(company or "(no company)")
    esc_link = html.escape(apply_link or "")
    esc_resume = html.escape(resume_path or "No current resume file on record")

    def _render_section(heading: str, rows: list[AnswersBank]) -> str:
        if not rows:
            return f"<h2>{html.escape(heading)}</h2><p><em>No entries stored.</em></p>"
        items_html = []
        for row in rows:
            k = html.escape(row.key)
            v = html.escape(row.answer)
            items_html.append(f"<tr><th>{k}</th><td>{v}</td></tr>")
        return (
            f"<h2>{html.escape(heading)}</h2>"
            "<table><tbody>"
            + "".join(items_html)
            + "</tbody></table>"
        )

    standard_html = _render_section(
        "Standard Answers", answers_grouped.get("standard", [])
    )
    sensitive_html = _render_section(
        "Sensitive Answers", answers_grouped.get("sensitive", [])
    )

    link_block = (
        f'<a href="{esc_link}" target="_blank" rel="noopener noreferrer">{esc_link}</a>'
        if esc_link
        else "<em>No link available</em>"
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Cheat Sheet - {esc_title}</title>
<style>
  body {{ font-family: system-ui, -apple-system, sans-serif; max-width: 820px; margin: 24px auto; padding: 0 16px; color: #1f2937; }}
  h1 {{ font-size: 1.5rem; margin-bottom: 4px; }}
  h2 {{ font-size: 1.15rem; margin-top: 24px; border-bottom: 1px solid #d1d5db; padding-bottom: 4px; }}
  .meta {{ background: #f3f4f6; padding: 12px 16px; border-radius: 6px; margin-bottom: 16px; }}
  .meta p {{ margin: 4px 0; }}
  table {{ width: 100%; border-collapse: collapse; margin-top: 8px; }}
  th, td {{ text-align: left; padding: 8px 10px; border-bottom: 1px solid #e5e7eb; vertical-align: top; }}
  th {{ width: 220px; font-weight: 600; color: #374151; }}
  td {{ white-space: pre-wrap; word-break: break-word; }}
  code {{ background: #f3f4f6; padding: 2px 6px; border-radius: 4px; }}
</style>
</head>
<body>
  <h1>{esc_title}</h1>
  <div class="meta">
    <p><strong>Company:</strong> {esc_company}</p>
    <p><strong>Apply Link:</strong> {link_block}</p>
    <p><strong>Resume File:</strong> <code>{esc_resume}</code></p>
  </div>
  {standard_html}
  {sensitive_html}
</body>
</html>
"""


def generate_cheat_sheet(
    session: Session,
    user_id: uuid.UUID,
    job: Job | None = None,
    apply_link: str | None = None,
    open_browser: bool = True,
    output_dir: str | None = None,
) -> Path:
    """Generate a cheat sheet HTML file under OUTPUT_DIR/prefill/<user_id>/ and optionally open it."""
    cleanup_old_prefill_artifacts(user_id, output_dir=output_dir)

    title = job.title if job and job.title else "Job Application"
    company = job.company if job and job.company else "Unknown Company"
    resolved_link = apply_link or ""
    if job and not resolved_link:
        resolved_link = _resolve_job_apply_link(session, user_id, job)

    resume = session.scalar(
        select(ResumeFile).where(
            ResumeFile.user_id == user_id,
            ResumeFile.is_current.is_(True),
        )
    )
    resume_path = resume.file_path if resume else None

    answers_grouped = list_answers(session, user_id)
    html_content = render_cheat_sheet_html(
        title=title,
        company=company,
        apply_link=resolved_link,
        answers_grouped=answers_grouped,
        resume_path=resume_path,
    )

    artifact_dir = get_prefill_artifact_dir(user_id, output_dir=output_dir)
    stamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%d_%H%M%S")
    job_tag = str(job.id)[:8] if job else "untracked"
    out_path = artifact_dir / f"cheat_sheet_{job_tag}_{stamp}.html"
    out_path.write_text(html_content, encoding="utf-8")

    logger.info("Generated cheat sheet for user %s at %s", user_id, out_path.name)

    if open_browser:
        if resolved_link:
            webbrowser.open(resolved_link)
        webbrowser.open(out_path.resolve().as_uri())

    return out_path
