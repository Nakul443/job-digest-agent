"""Excel digest workbook generator using openpyxl.

Builds a three-tab workbook:
1. Today's Jobs (capped at 200, ranked by score)
2. Filtered Out (reasons for rejection)
3. Run Summary (batch metrics)

Features:
- Mobile & desktop readable with frozen header rows and filters.
- Score color bands: Green (>= 70), Yellow (50-69), Grey (< 50).
- Clickable hyperlinks and application status dropdown validation.
- Formula injection protection and control character sanitation.
"""

import datetime
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from jobagent.config import get_settings
from jobagent.db.models import (
    Digest,
    FilteredOut,
    JobDetail,
    RawEmail,
    Run,
    Score,
    User,
)
from jobagent.runs import get_or_create_today_run

# Named styling constants
SCORE_GREEN_FILL = PatternFill(
    start_color="D1E7DD", end_color="D1E7DD", fill_type="solid"
)
SCORE_YELLOW_FILL = PatternFill(
    start_color="FFF3CD", end_color="FFF3CD", fill_type="solid"
)
SCORE_GREY_FILL = PatternFill(
    start_color="E2E3E5", end_color="E2E3E5", fill_type="solid"
)

HEADER_FILL = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFF")

THIN_BORDER = Border(
    left=Side(style="thin", color="D3D3D3"),
    right=Side(style="thin", color="D3D3D3"),
    top=Side(style="thin", color="D3D3D3"),
    bottom=Side(style="thin", color="D3D3D3"),
)

SOURCE_PRIORITY = ["wellfound", "instahyre", "indeed", "naukri", "linkedin"]
MAX_JOBS_CAP: int = 200

# Regex to strip invalid XML control characters that break openpyxl
_ILLEGAL_CHARACTERS_RE = re.compile(r"[\x00-\x08\x0b-\x0c\x0e-\x1f\x7f-\x84\x86-\x9f]")


def sanitize_text(val: Any) -> str:
    """Sanitize strings against formula injection and invalid XML control characters."""
    if val is None:
        return ""
    text_val = str(val)
    # Strip illegal XML characters
    text_val = _ILLEGAL_CHARACTERS_RE.sub("", text_val)

    # Formula injection guard: if string starts with =, +, -, or @, prepend a space or quote
    if text_val and text_val[0] in ("=", "+", "-", "@"):
        return f"'{text_val}"
    return text_val


def pick_best_and_other_links(
    sources: list[dict[str, Any]],
) -> tuple[str | None, str | None]:
    """Pick primary apply link based on priority order and format other links.

    Priority: wellfound > instahyre > indeed > naukri > linkedin > others.
    """
    if not sources:
        return None, None

    def priority_key(src_dict: dict[str, Any]) -> int:
        src_name = (src_dict.get("source") or "").lower().strip()
        try:
            return SOURCE_PRIORITY.index(src_name)
        except ValueError:
            return 999

    sorted_sources = sorted(sources, key=priority_key)

    primary_src = sorted_sources[0]
    apply_link = primary_src.get("link_clean") or primary_src.get("link_original")

    other_links_list: list[str] = []
    for s in sorted_sources[1:]:
        link = s.get("link_clean") or s.get("link_original")
        s_name = s.get("source") or "link"
        if link:
            other_links_list.append(f"{s_name}: {link}")

    other_links = ", ".join(other_links_list) if other_links_list else None
    return apply_link, other_links


def get_score_fill(score: int | None) -> PatternFill | None:
    """Return color fill matching named score band."""
    if score is None:
        return None
    if score >= 70:
        return SCORE_GREEN_FILL
    elif score >= 50:
        return SCORE_YELLOW_FILL
    return SCORE_GREY_FILL


@dataclass
class JobRowData:
    """Data object for main sheet row."""

    score: int
    title: str | None
    company: str | None
    why_it_fits: str
    apply_link: str | None
    location: str | None
    work_mode: str | None
    matched_skills: list[str]
    missing_skills: list[str] = field(default_factory=list)
    experience_required: str | None = None
    sponsorship: str | None = None
    flags: list[str] = field(default_factory=list)
    seen_on: list[str] = field(default_factory=list)
    platform: str = "unknown"
    other_links: str | None = None


@dataclass
class FilteredRowData:
    """Data object for filtered out sheet row."""

    title: str | None
    company: str | None
    location: str | None
    rule: str
    reason: str
    seen_on: list[str]
    link: str | None


def build_digest_workbook(
    scored_jobs: list[JobRowData],
    filtered_jobs: list[FilteredRowData],
    summary_data: dict[str, Any],
) -> openpyxl.Workbook:
    """Build three-tab digest workbook with formatting and validation."""
    wb = openpyxl.Workbook()
    # Remove default sheet
    default_sheet = wb.active
    if default_sheet is not None:
        wb.remove(default_sheet)

    # --- TAB 1: Today's Jobs ---
    ws_jobs = wb.create_sheet(title="Today's Jobs")
    ws_jobs.views.sheetView[0].showGridLines = True
    ws_jobs.freeze_panes = "A2"

    job_headers = [
        "Score",
        "Title",
        "Company",
        "Why it fits",
        "Apply link",
        "Location",
        "Work mode",
        "Matched skills",
        "Missing skills",
        "Experience required",
        "Sponsorship",
        "Flags",
        "Seen on",
        "Platform",
        "Other links",
        "Application status",
    ]
    ws_jobs.append(job_headers)

    # Style Header
    for col_idx in range(1, len(job_headers) + 1):
        cell = ws_jobs.cell(row=1, column=col_idx)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(
            horizontal="center", vertical="center", wrap_text=True
        )

    # Stable sort: score desc, company asc, title asc
    sorted_jobs = sorted(
        scored_jobs,
        key=lambda j: (-j.score, (j.company or "").lower(), (j.title or "").lower()),
    )

    display_jobs = sorted_jobs[:MAX_JOBS_CAP]

    for row_idx, j in enumerate(display_jobs, start=2):
        sponsorship_val = j.sponsorship if "outside_home_location" in j.flags else ""
        skills_str = ", ".join(j.matched_skills) if j.matched_skills else ""
        missing_skills_str = ", ".join(j.missing_skills) if j.missing_skills else ""
        flags_str = ", ".join(j.flags) if j.flags else ""
        seen_str = ", ".join(j.seen_on) if j.seen_on else ""

        row_values = [
            j.score,
            sanitize_text(j.title),
            sanitize_text(j.company),
            sanitize_text(j.why_it_fits),
            "Apply" if j.apply_link else "",
            sanitize_text(j.location),
            sanitize_text(j.work_mode),
            sanitize_text(skills_str),
            sanitize_text(missing_skills_str),
            sanitize_text(j.experience_required),
            sanitize_text(sponsorship_val),
            sanitize_text(flags_str),
            sanitize_text(seen_str),
            sanitize_text(j.platform or "unknown"),
            sanitize_text(j.other_links),
            "",  # Application status
        ]
        ws_jobs.append(row_values)

        # Style score cell
        score_cell = ws_jobs.cell(row=row_idx, column=1)
        score_cell.fill = get_score_fill(j.score) or PatternFill()
        score_cell.alignment = Alignment(horizontal="center", vertical="center")
        score_cell.font = Font(bold=True)

        # Apply hyperlink on column 5
        if j.apply_link:
            link_cell = ws_jobs.cell(row=row_idx, column=5)
            link_cell.hyperlink = j.apply_link
            link_cell.font = Font(color="0563C1", underline="single")
            link_cell.alignment = Alignment(horizontal="center", vertical="center")

        # Wrap text for "Why it fits"
        ws_jobs.cell(row=row_idx, column=4).alignment = Alignment(
            wrap_text=True, vertical="top"
        )

        # Borders
        for c in range(1, len(job_headers) + 1):
            ws_jobs.cell(row=row_idx, column=c).border = THIN_BORDER

    # Add Dropdown Validation for Application status (column 16: P)
    dv = DataValidation(
        type="list",
        formula1='"applied,interview,rejected"',
        allow_blank=True,
    )
    ws_jobs.add_data_validation(dv)
    if len(display_jobs) > 0:
        dv.add(f"P2:P{len(display_jobs) + 1}")
    else:
        dv.add("P2:P10")

    # Set filter range on jobs sheet
    max_job_row = max(len(display_jobs) + 1, 1)
    ws_jobs.auto_filter.ref = f"A1:{get_column_letter(len(job_headers))}{max_job_row}"

    # Auto-fit column widths (within sensible bounds)
    for col in ws_jobs.columns:
        max_len = 0
        col_letter = get_column_letter(col[0].column)
        for cell in col:
            val = str(cell.value or "")
            if cell.column == 4:  # Why it fits column capped
                max_len = max(max_len, min(len(val), 40))
            else:
                max_len = max(max_len, len(val))
        ws_jobs.column_dimensions[col_letter].width = max(max_len + 3, 12)

    # --- TAB 2: Filtered Out ---
    ws_filtered = wb.create_sheet(title="Filtered Out")
    ws_filtered.views.sheetView[0].showGridLines = True
    ws_filtered.freeze_panes = "A2"

    filtered_headers = [
        "Title",
        "Company",
        "Location",
        "Rule",
        "Reason",
        "Seen on",
        "Link",
    ]
    ws_filtered.append(filtered_headers)

    for col_idx in range(1, len(filtered_headers) + 1):
        cell = ws_filtered.cell(row=1, column=col_idx)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center")

    sorted_filtered = sorted(
        filtered_jobs,
        key=lambda f: (
            f.rule.lower(),
            (f.company or "").lower(),
            (f.title or "").lower(),
        ),
    )

    for row_idx, f in enumerate(sorted_filtered, start=2):
        seen_str = ", ".join(f.seen_on) if f.seen_on else ""
        ws_filtered.append(
            [
                sanitize_text(f.title),
                sanitize_text(f.company),
                sanitize_text(f.location),
                sanitize_text(f.rule),
                sanitize_text(f.reason),
                sanitize_text(seen_str),
                "View" if f.link else "",
            ]
        )

        if f.link:
            link_cell = ws_filtered.cell(row=row_idx, column=7)
            link_cell.hyperlink = f.link
            link_cell.font = Font(color="0563C1", underline="single")
            link_cell.alignment = Alignment(horizontal="center", vertical="center")

        ws_filtered.cell(row=row_idx, column=5).alignment = Alignment(
            wrap_text=True, vertical="top"
        )

        for c in range(1, len(filtered_headers) + 1):
            ws_filtered.cell(row=row_idx, column=c).border = THIN_BORDER

    max_filt_row = max(len(sorted_filtered) + 1, 1)
    ws_filtered.auto_filter.ref = (
        f"A1:{get_column_letter(len(filtered_headers))}{max_filt_row}"
    )

    for col in ws_filtered.columns:
        col_letter = get_column_letter(col[0].column)
        max_len = max(len(str(cell.value or "")) for cell in col)
        ws_filtered.column_dimensions[col_letter].width = max(min(max_len + 3, 50), 12)

    # --- TAB 3: Run Summary ---
    ws_summary = wb.create_sheet(title="Run Summary")
    ws_summary.views.sheetView[0].showGridLines = True
    ws_summary.freeze_panes = "A2"

    summary_headers = ["Metric", "Value"]
    ws_summary.append(summary_headers)
    for c in range(1, 3):
        cell = ws_summary.cell(row=1, column=c)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center")

    for k, v in summary_data.items():
        ws_summary.append([sanitize_text(k), sanitize_text(v)])

    for row_idx in range(2, len(summary_data) + 2):
        for c in range(1, 3):
            ws_summary.cell(row=row_idx, column=c).border = THIN_BORDER
        ws_summary.cell(row=row_idx, column=1).font = Font(bold=True)

    ws_summary.column_dimensions["A"].width = 35
    ws_summary.column_dimensions["B"].width = 40

    return wb


def cleanup_old_digests(user_output_dir: Path, retention_days: int = 30) -> int:
    """Delete digest files older than retention_days for this user."""
    if not user_output_dir.exists():
        return 0

    now = datetime.datetime.now(datetime.UTC)
    deleted_count = 0
    pattern = re.compile(r"^digest_\d{4}-\d{2}-\d{2}\.xlsx$")

    for file_path in user_output_dir.iterdir():
        if file_path.is_file() and pattern.match(file_path.name):
            try:
                mtime = datetime.datetime.fromtimestamp(
                    file_path.stat().st_mtime, tz=datetime.UTC
                )
                if (now - mtime).days > retention_days:
                    file_path.unlink()
                    deleted_count += 1
            except OSError:
                pass
    return deleted_count


def build_daily_digest(
    session: Session,
    user_id: uuid.UUID,
    run_id: uuid.UUID | None = None,
) -> Digest:
    """Build daily Excel digest workbook for a user's run and update database."""
    user = session.get(User, user_id)
    if not user:
        raise ValueError(f"User {user_id} not found")

    if run_id:
        run = session.get(Run, run_id)
        if not run:
            raise ValueError(f"Run {run_id} not found")
    else:
        run = get_or_create_today_run(session, user_id)

    # Check if digest exists and is already sent
    existing_digest = session.scalar(select(Digest).where(Digest.run_id == run.id))
    if existing_digest and existing_digest.status == "sent":
        raise ValueError(
            f"Digest for run {run.id} has already been sent. Rebuilding is not allowed."
        )

    # Query scores for this run
    scores = session.scalars(
        select(Score).where(Score.run_id == run.id).order_by(Score.score.desc())
    ).all()

    # Query filtered_out for this run
    filtered_out_records = session.scalars(
        select(FilteredOut).where(FilteredOut.run_id == run.id)
    ).all()

    # Build JobRowData items
    scored_rows: list[JobRowData] = []
    top_score: int | None = None
    limited_info_count = 0

    for s in scores:
        job = s.job
        # Expired jobs never appear in the main tab
        if job and job.status == "expired":
            continue

        if top_score is None or s.score > top_score:
            top_score = s.score

        sources_list = []
        if job and job.sources:
            for src in job.sources:
                sources_list.append(
                    {
                        "source": src.source,
                        "link_clean": src.link_clean,
                        "link_original": src.link_original,
                    }
                )

        apply_link, other_links = pick_best_and_other_links(sources_list)
        platform_val = "unknown"
        if job and job.detail:
            if job.detail.final_link:
                apply_link = job.detail.final_link
            if job.detail.platform:
                platform_val = job.detail.platform

        seen_sources = [src["source"] for src in sources_list if src.get("source")]

        flags_list = list(s.flags) if s.flags else []
        if "limited_info" in flags_list:
            limited_info_count += 1

        scored_rows.append(
            JobRowData(
                score=s.score,
                title=job.title if job else None,
                company=job.company if job else None,
                why_it_fits=s.reason,
                apply_link=apply_link,
                location=job.location if job else None,
                work_mode=job.work_mode if job else None,
                matched_skills=s.matched_skills or [],
                missing_skills=s.missing_skills or [],
                experience_required=s.experience_required,
                sponsorship=s.sponsorship,
                flags=flags_list,
                seen_on=seen_sources,
                platform=platform_val,
                other_links=other_links,
            )
        )

    # Build FilteredRowData items
    filtered_rows: list[FilteredRowData] = []
    for f in filtered_out_records:
        job = f.job
        sources_list = []
        if job and job.sources:
            for src in job.sources:
                sources_list.append(
                    {
                        "source": src.source,
                        "link_clean": src.link_clean,
                        "link_original": src.link_original,
                    }
                )
        apply_link, _ = pick_best_and_other_links(sources_list)
        seen_sources = [src["source"] for src in sources_list if src.get("source")]

        filtered_rows.append(
            FilteredRowData(
                title=job.title if job else (job.title_raw if job else None),
                company=job.company if job else (job.company_raw if job else None),
                location=job.location if job else (job.location_raw if job else None),
                rule=f.rule,
                reason=f.reason,
                seen_on=seen_sources,
                link=apply_link,
            )
        )

    # Count failed and partial emails for this run
    raw_emails_run = session.scalars(
        select(RawEmail).where(RawEmail.run_id == run.id)
    ).all()
    failed_emails = sum(1 for e in raw_emails_run if e.status == "failed")
    partial_emails = sum(1 for e in raw_emails_run if e.status == "partial")

    profile_version_val = (
        scores[0].profile_version
        if scores
        else (
            filtered_out_records[0].profile_version if filtered_out_records else "None"
        )
    )
    scorer_name_val = scores[0].scored_by if scores else "rules-v1"

    total_scored_count = len(scored_rows)
    main_tab_rows = min(total_scored_count, MAX_JOBS_CAP)
    cut_rows = max(0, total_scored_count - MAX_JOBS_CAP)

    # Rule breakdown for filtered jobs
    rules_tally: dict[str, int] = {}
    below_floor_count = 0
    for f in filtered_out_records:
        if f.rule == "below_floor":
            below_floor_count += 1
        else:
            rules_tally[f.rule] = rules_tally.get(f.rule, 0) + 1

    llm_failed_count = sum(1 for s in scores if s.llm_status == "failed")
    providers_used = set(
        f"{s.llm_provider} ({s.llm_model})"
        for s in scores
        if s.llm_provider and s.llm_model
    )
    scored_by_val = (
        ", ".join(sorted(providers_used)) if providers_used else "rules only"
    )

    details_fetched_val = run.details_fetched or 0
    details_unavailable_val = run.details_unavailable or 0
    details_expired_val = run.details_expired or 0
    skipped_prefilter_count = (
        session.scalar(
            select(func.count(JobDetail.id)).where(
                JobDetail.user_id == user_id,
                JobDetail.detail_status == "skipped_prefilter",
                func.date(JobDetail.fetched_at) == run.run_date,
            )
        )
        or 0
    )

    summary_data = {
        "Run Date": str(run.run_date),
        "User Email": user.email,
        "Profile Version": str(profile_version_val),
        "Scorer": scorer_name_val,
        "Scored by": scored_by_val,
        "Jobs scored by rules only because the LLM failed": llm_failed_count,
        "Emails Read": run.emails_read,
        "Emails Skipped": run.emails_skipped,
        "Failed / Partial Emails": f"{failed_emails} failed, {partial_emails} partial",
        "Jobs Found": run.jobs_found,
        "Details Fetched": details_fetched_val,
        "Details Unavailable": details_unavailable_val,
        "Details Expired": details_expired_val,
        "Details Skipped by Pre-filter": skipped_prefilter_count,
        "Jobs Scored": total_scored_count,
        "Jobs Below Floor": below_floor_count,
        "Jobs Filtered by Rule": str(rules_tally) if rules_tally else "0",
        "Rows in Main Tab": main_tab_rows,
        "Rows Cut by 200 Cap": cut_rows,
        "Jobs Flagged limited_info": limited_info_count,
    }

    # Generate workbook
    wb = build_digest_workbook(scored_rows, filtered_rows, summary_data)

    # Save to user output directory: OUTPUT_DIR / <user_id> / digest_YYYY-MM-DD.xlsx
    settings = get_settings()
    base_output = Path(settings.OUTPUT_DIR)
    user_output_dir = base_output / str(user_id)
    user_output_dir.mkdir(parents=True, exist_ok=True)

    file_name = f"digest_{run.run_date.strftime('%Y-%m-%d')}.xlsx"
    file_path = user_output_dir / file_name

    wb.save(file_path)

    # Cleanup files older than 30 days
    cleanup_old_digests(user_output_dir, retention_days=30)

    # Update or create Digest row
    if existing_digest:
        existing_digest.file_path = str(file_path)
        existing_digest.job_count = main_tab_rows
        existing_digest.filtered_count = len(filtered_rows)
        existing_digest.top_score = top_score
        existing_digest.status = "built"
        digest_record = existing_digest
    else:
        digest_record = Digest(
            id=uuid.uuid4(),
            user_id=user_id,
            run_id=run.id,
            file_path=str(file_path),
            job_count=main_tab_rows,
            filtered_count=len(filtered_rows),
            top_score=top_score,
            status="built",
        )
        session.add(digest_record)

    run.current_step = "digest_built"
    session.commit()

    return digest_record
