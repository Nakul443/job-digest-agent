"""LangGraph Prefill Agent (Phase 6E).

Graph flow (Section 12.1):
  load_context -> check_platform -> [unsupported -> cheat_sheet -> END]
                                 -> [supported -> open_form -> (blocker?)
                                       -> captcha -> wait_for_user -> read_fields
                                       -> login/closed/unrecognised -> finalize -> END
                                       -> none -> read_fields]
  read_fields -> decide_answers -> fill -> verify -> (loop? -> read_fields | finalize -> END)

Guarantees:
- Never touches a raw Playwright object; uses only ALLOWED_FACADE_METHODS.
- No LangChain model wrappers, no LangSmith/tracing, no checkpointing/persistence.
- Sensitive fields cause ZERO LLM calls.
- Never submits.
"""

import datetime
import logging
import shutil
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypedDict

from langgraph.graph import END, StateGraph
from sqlalchemy import select
from sqlalchemy.orm import Session

from jobagent.config import get_settings
from jobagent.db.models import (
    AnswersBank,
    Application,
    Job,
    JobDetail,
    Profile,
    ResumeFile,
    User,
)
from jobagent.llm.interface import run_task
from jobagent.llm.providers.base import BaseLLMProvider
from jobagent.llm.tasks.draft_answer import DraftAnswerInput
from jobagent.llm.tasks.map_fields import (
    CandidateKeyInput,
    MapFieldItemInput,
    MapFieldsInput,
)
from jobagent.prefill.adapters.base import PlatformAdapter
from jobagent.prefill.adapters.greenhouse import GreenhouseAdapter
from jobagent.prefill.adapters.lever import LeverAdapter
from jobagent.prefill.answers import list_answers
from jobagent.prefill.cheat_sheet import generate_cheat_sheet
from jobagent.prefill.config import (
    DEFAULT_DRAFT_MAX_LENGTH,
    MAX_FILL_ROUNDS,
    MAX_LLM_CALLS_PER_PREFILL,
)
from jobagent.prefill.facade import ALLOWED_FACADE_METHODS, BrowserFacade
from jobagent.prefill.fields import BlockerKind, FillResult, FormField
from jobagent.prefill.matching import match_answer, match_option
from jobagent.prefill.report import (
    FieldReportEntry,
    render_prefill_report_markdown,
    run_learning_step,
    summarize_outcomes,
    write_prefill_report,
)
from jobagent.prefill.sensitive import is_sensitive_field
from jobagent.prefill.tracking import (
    cleanup_old_prefill_artifacts,
    get_prefill_artifact_dir,
)

logger = logging.getLogger(__name__)

AI_DRAFT_MARKER = "[AI DRAFT - review and edit before submitting]"

# Fixed tool list used by the agent (asserted in 6E Test 14)
AGENT_TOOL_NAMES: frozenset[str] = ALLOWED_FACADE_METHODS


def delete_user_prefill_artifacts(
    user_id: uuid.UUID, output_dir: str | None = None
) -> bool:
    """Delete OUTPUT_DIR/prefill/<user_id>/ directory when deleting a user."""
    base = Path(output_dir) if output_dir else Path(get_settings().OUTPUT_DIR)
    user_dir = base / "prefill" / str(user_id)
    if user_dir.exists():
        shutil.rmtree(user_dir, ignore_errors=True)
        return True
    return False


class PrefillState(TypedDict, total=False):
    """In-memory state passed between LangGraph nodes."""

    user_id: uuid.UUID
    job_id: uuid.UUID | None
    job_title: str
    job_company: str
    job_description: str | None
    apply_link: str
    platform: str
    is_supported: bool
    profile_summary: dict[str, Any]
    allowed_links: list[str]
    answers_standard: list[AnswersBank]
    answers_all: list[AnswersBank]
    resume_path: str | None
    missing_resume: bool
    blocker: BlockerKind
    blocker_note: str
    round_num: int
    fields: list[FormField]
    handled_field_ids: set[str]
    retry_counts: dict[str, int]
    decisions: list[dict[str, Any]]
    fill_results: dict[str, FillResult]
    report_entries: dict[str, FieldReportEntry]
    llm_calls_used: int
    should_continue: bool
    cheat_sheet_path: str | None
    report_path: str | None
    screenshot_path: str | None
    summary: dict[str, int]
    learned_keys: list[str]


def _get_supported_adapter(platform: str, apply_link: str) -> PlatformAdapter | None:
    """Return adapter only if platform is greenhouse/lever AND link host agrees (Section 12.3)."""
    p = (platform or "").strip().lower()
    if p == "greenhouse":
        adapter: PlatformAdapter = GreenhouseAdapter()
        if adapter.matches_url(apply_link) or apply_link.startswith("file://"):
            return adapter
    elif p == "lever":
        adapter = LeverAdapter()
        if adapter.matches_url(apply_link) or apply_link.startswith("file://"):
            return adapter
    return None


def _upsert_application_record(
    session: Session,
    user_id: uuid.UUID,
    job_id: uuid.UUID | None,
    platform: str | None,
    summary: dict[str, int] | None = None,
    report_path: str | None = None,
    screenshot_path: str | None = None,
) -> Application | None:
    if not job_id:
        return None
    now = datetime.datetime.now(datetime.UTC)
    app = session.scalar(
        select(Application).where(
            Application.user_id == user_id,
            Application.job_id == job_id,
        )
    )
    if app:
        app.status = "prefill_started"
        if platform:
            app.platform = platform
        if summary is not None:
            app.summary = summary
        if report_path is not None:
            app.report_path = report_path
        if screenshot_path is not None:
            app.screenshot_path = screenshot_path
        app.started_at = app.started_at or now
        app.updated_at = now
        session.commit()
        return app

    app = Application(
        id=uuid.uuid4(),
        user_id=user_id,
        job_id=job_id,
        platform=platform,
        status="prefill_started",
        summary=summary,
        report_path=report_path,
        screenshot_path=screenshot_path,
        started_at=now,
        created_at=now,
        updated_at=now,
    )
    session.add(app)
    session.commit()
    return app


def run_prefill_graph(
    session: Session,
    user: User,
    job: Job | None = None,
    apply_link: str | None = None,
    platform_override: str | None = None,
    facade_factory: Callable[[PlatformAdapter], Any] | None = None,
    provider_override: BaseLLMProvider | None = None,
    output_dir: str | None = None,
    interactive: bool = True,
    open_cheat_sheet_browser: bool = True,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
    max_rounds: int = MAX_FILL_ROUNDS,
    max_llm_calls: int = MAX_LLM_CALLS_PER_PREFILL,
) -> PrefillState:
    """Build and execute the LangGraph prefill workflow for one job."""

    facade_holder: dict[str, Any] = {"facade": None}

    def load_context(state: PrefillState) -> PrefillState:
        cleanup_old_prefill_artifacts(user.id, output_dir=output_dir)

        detail = None
        if job:
            detail = session.scalar(
                select(JobDetail).where(
                    JobDetail.user_id == user.id,
                    JobDetail.job_id == job.id,
                )
            )

        resolved_link = (apply_link or (detail.final_link if detail else "") or "").strip()
        resolved_platform = (
            platform_override
            or (detail.platform if detail and detail.platform else "unknown")
        ).strip().lower()

        profile = session.scalar(
            select(Profile).where(
                Profile.user_id == user.id,
                Profile.is_current.is_(True),
            )
        )
        profile_summary: dict[str, Any] = {
            "skills": list(profile.skills) if profile and profile.skills else [],
            "experience_entries": list(profile.experience_entries)
            if profile and profile.experience_entries
            else [],
            "education": list(profile.education) if profile and profile.education else [],
            "projects": list(profile.projects) if profile and profile.projects else [],
        }
        allowed_links = list(profile.links) if profile and profile.links else []

        grouped = list_answers(session, user.id)
        std_answers = grouped.get("standard", [])
        all_answers = std_answers + grouped.get("sensitive", [])

        resume = session.scalar(
            select(ResumeFile).where(
                ResumeFile.user_id == user.id,
                ResumeFile.is_current.is_(True),
            )
        )
        resume_path = resume.file_path if resume else None

        return {
            **state,
            "user_id": user.id,
            "job_id": job.id if job else None,
            "job_title": (job.title if job and job.title else "Job Application"),
            "job_company": (job.company if job and job.company else "Company"),
            "job_description": detail.description_text if detail else None,
            "apply_link": resolved_link,
            "platform": resolved_platform,
            "profile_summary": profile_summary,
            "allowed_links": allowed_links,
            "answers_standard": std_answers,
            "answers_all": all_answers,
            "resume_path": resume_path,
            "missing_resume": resume_path is None,
            "blocker": "none",
            "blocker_note": "",
            "round_num": 0,
            "fields": [],
            "handled_field_ids": set(),
            "retry_counts": {},
            "decisions": [],
            "fill_results": {},
            "report_entries": {},
            "llm_calls_used": 0,
            "should_continue": False,
        }

    def check_platform(state: PrefillState) -> PrefillState:
        adapter = _get_supported_adapter(state["platform"], state["apply_link"])
        return {**state, "is_supported": adapter is not None}

    def route_platform(state: PrefillState) -> str:
        return "supported" if state.get("is_supported") else "unsupported"

    def cheat_sheet_node(state: PrefillState) -> PrefillState:
        out_path = generate_cheat_sheet(
            session=session,
            user_id=user.id,
            job=job,
            apply_link=state["apply_link"],
            open_browser=open_cheat_sheet_browser,
            output_dir=output_dir,
        )
        output_fn(
            f"Platform '{state['platform']}' is not supported for browser prefill. "
            f"Generated cheat sheet at: {out_path}"
        )
        return {**state, "cheat_sheet_path": str(out_path)}

    def open_form_node(state: PrefillState) -> PrefillState:
        adapter = _get_supported_adapter(state["platform"], state["apply_link"])
        assert adapter is not None
        facade = (
            facade_factory(adapter)
            if facade_factory
            else BrowserFacade(adapter=adapter, headless=False)
        )
        facade_holder["facade"] = facade

        _upsert_application_record(
            session=session,
            user_id=user.id,
            job_id=state.get("job_id"),
            platform=state["platform"],
        )

        blocker, note = facade.open_form(state["apply_link"])
        return {**state, "blocker": blocker, "blocker_note": note}

    def route_after_open(state: PrefillState) -> str:
        b = state.get("blocker", "none")
        if b == "captcha":
            return "captcha"
        if b in ("login", "closed", "unrecognised_form"):
            return "blocked"
        return "ok"

    def wait_for_captcha_node(state: PrefillState) -> PrefillState:
        facade = facade_holder["facade"]
        facade.wait_for_user(
            "CAPTCHA detected. Please solve it in the browser, then press Enter here to continue...",
            input_fn=input_fn,
        )
        blocker, note = facade.check_blockers()
        return {**state, "blocker": blocker, "blocker_note": note}

    def read_fields_node(state: PrefillState) -> PrefillState:
        facade = facade_holder["facade"]
        fields = facade.read_fields()
        return {
            **state,
            "fields": fields,
            "round_num": state.get("round_num", 0) + 1,
        }

    def decide_answers_node(state: PrefillState) -> PrefillState:
        handled = set(state.get("handled_field_ids", set()))
        report_entries = dict(state.get("report_entries", {}))
        llm_calls_used = state.get("llm_calls_used", 0)
        decisions: list[dict[str, Any]] = []

        unmatched_standard: list[FormField] = []
        open_ended_required: list[FormField] = []

        for f in state.get("fields", []):
            if f.field_id in handled:
                continue

            # 1. Resume file input
            if f.field_type == "file" and f.is_resume_input:
                if state.get("resume_path"):
                    decisions.append(
                        {"field": f, "action": "upload_resume", "value": state["resume_path"], "outcome": "resume_upload"}
                    )
                else:
                    report_entries[f.field_id] = FieldReportEntry(
                        field_id=f.field_id,
                        label=f.label,
                        field_type=f.field_type,
                        required=f.required,
                        outcome="blank_no_answer",
                        note="No current resume file on record",
                        section_heading=f.section_heading,
                    )
                    handled.add(f.field_id)
                continue

            # 2. Other file input or unsupported field
            if f.field_type in ("file", "unsupported"):
                report_entries[f.field_id] = FieldReportEntry(
                    field_id=f.field_id,
                    label=f.label,
                    field_type=f.field_type,
                    required=f.required,
                    outcome="blank_unsupported",
                    note="Unsupported file or field type",
                    section_heading=f.section_heading,
                )
                handled.add(f.field_id)
                continue

            # 3. Already filled by site
            if f.current_value and f.current_value.strip():
                report_entries[f.field_id] = FieldReportEntry(
                    field_id=f.field_id,
                    label=f.label,
                    field_type=f.field_type,
                    required=f.required,
                    outcome="already_filled",
                    section_heading=f.section_heading,
                )
                handled.add(f.field_id)
                continue

            # 4. Sensitive field -> deterministic bank match ONLY (zero LLM calls)
            if is_sensitive_field(f.label, f.section_heading, f.field_type):
                m = match_answer(f.label, state["answers_all"])
                if m.status == "matched" and m.entry:
                    val = m.entry.answer
                    if f.field_type in ("select", "radio") and f.option_labels:
                        om = match_option(val, f.option_labels)
                        if om.status == "matched" and om.option:
                            decisions.append({"field": f, "action": "fill", "value": om.option, "outcome": "bank_exact"})
                        else:
                            report_entries[f.field_id] = FieldReportEntry(
                                field_id=f.field_id,
                                label=f.label,
                                field_type=f.field_type,
                                required=f.required,
                                outcome="blank_ambiguous",
                                note="ambiguous_option",
                                section_heading=f.section_heading,
                            )
                            handled.add(f.field_id)
                    else:
                        decisions.append({"field": f, "action": "fill", "value": val, "outcome": "bank_exact"})
                elif m.status == "ambiguous":
                    report_entries[f.field_id] = FieldReportEntry(
                        field_id=f.field_id,
                        label=f.label,
                        field_type=f.field_type,
                        required=f.required,
                        outcome="blank_ambiguous",
                        note="ambiguous_pattern",
                        section_heading=f.section_heading,
                    )
                    handled.add(f.field_id)
                else:
                    report_entries[f.field_id] = FieldReportEntry(
                        field_id=f.field_id,
                        label=f.label,
                        field_type=f.field_type,
                        required=f.required,
                        outcome="blank_sensitive_no_answer",
                        section_heading=f.section_heading,
                    )
                    handled.add(f.field_id)
                continue

            # 5. Deterministic bank match (standard)
            m = match_answer(f.label, state["answers_all"])
            if m.status == "matched" and m.entry:
                val = m.entry.answer
                if f.field_type in ("select", "radio") and f.option_labels:
                    om = match_option(val, f.option_labels)
                    if om.status == "matched" and om.option:
                        decisions.append({"field": f, "action": "fill", "value": om.option, "outcome": "bank_exact"})
                    else:
                        report_entries[f.field_id] = FieldReportEntry(
                            field_id=f.field_id,
                            label=f.label,
                            field_type=f.field_type,
                            required=f.required,
                            outcome="blank_ambiguous",
                            note="ambiguous_option",
                            section_heading=f.section_heading,
                        )
                        handled.add(f.field_id)
                else:
                    decisions.append({"field": f, "action": "fill", "value": val, "outcome": "bank_exact"})
                continue
            elif m.status == "ambiguous":
                report_entries[f.field_id] = FieldReportEntry(
                    field_id=f.field_id,
                    label=f.label,
                    field_type=f.field_type,
                    required=f.required,
                    outcome="blank_ambiguous",
                    note="ambiguous_pattern",
                    section_heading=f.section_heading,
                )
                handled.add(f.field_id)
                continue

            # 6. Required open-ended textarea -> AI draft
            if f.field_type == "textarea" and f.required:
                open_ended_required.append(f)
                continue

            # Optional open-ended textarea -> NOT drafted (leave blank)
            if f.field_type == "textarea" and not f.required:
                report_entries[f.field_id] = FieldReportEntry(
                    field_id=f.field_id,
                    label=f.label,
                    field_type=f.field_type,
                    required=f.required,
                    outcome="blank_no_answer",
                    note="Optional open-ended field not drafted",
                    section_heading=f.section_heading,
                )
                handled.add(f.field_id)
                continue

            # 7. Other standard field -> candidate for map_fields LLM task
            unmatched_standard.append(f)

        # Call map_fields once per round for eligible standard fields
        if unmatched_standard and state["answers_standard"] and llm_calls_used < max_llm_calls:
            candidates = [
                CandidateKeyInput(key=a.key, patterns=list(a.question_patterns or []))
                for a in state["answers_standard"]
            ]
            map_inp = MapFieldsInput(
                fields=[
                    MapFieldItemInput(
                        field_id=f.field_id,
                        label=f.label,
                        field_type=f.field_type,
                        required=f.required,
                        option_labels=f.option_labels,
                        section_heading=f.section_heading,
                    )
                    for f in unmatched_standard
                ],
                candidates=candidates,
            )
            try:
                llm_calls_used += 1
                res = run_task(
                    "map_fields",
                    map_inp,
                    user,
                    session,
                    provider_override=provider_override,
                )
                std_by_key = {a.key: a.answer for a in state["answers_standard"]}
                accepted = res.data.accepted
                for f in unmatched_standard:
                    if f.field_id in accepted and accepted[f.field_id] in std_by_key:
                        val = std_by_key[accepted[f.field_id]]
                        if f.field_type in ("select", "radio") and f.option_labels:
                            om = match_option(val, f.option_labels)
                            if om.status == "matched" and om.option:
                                decisions.append(
                                    {"field": f, "action": "fill", "value": om.option, "outcome": "llm_mapped"}
                                )
                            else:
                                report_entries[f.field_id] = FieldReportEntry(
                                    field_id=f.field_id,
                                    label=f.label,
                                    field_type=f.field_type,
                                    required=f.required,
                                    outcome="blank_ambiguous",
                                    note="ambiguous_option",
                                    section_heading=f.section_heading,
                                )
                                handled.add(f.field_id)
                        else:
                            decisions.append(
                                {"field": f, "action": "fill", "value": val, "outcome": "llm_mapped"}
                            )
                    else:
                        report_entries[f.field_id] = FieldReportEntry(
                            field_id=f.field_id,
                            label=f.label,
                            field_type=f.field_type,
                            required=f.required,
                            outcome="blank_low_confidence",
                            note="low_confidence_mapping",
                            section_heading=f.section_heading,
                        )
                        handled.add(f.field_id)
            except Exception as exc:
                logger.warning("map_fields task failed: %s", exc)
                for f in unmatched_standard:
                    report_entries[f.field_id] = FieldReportEntry(
                        field_id=f.field_id,
                        label=f.label,
                        field_type=f.field_type,
                        required=f.required,
                        outcome="blank_no_answer",
                        section_heading=f.section_heading,
                    )
                    handled.add(f.field_id)
        else:
            for f in unmatched_standard:
                report_entries[f.field_id] = FieldReportEntry(
                    field_id=f.field_id,
                    label=f.label,
                    field_type=f.field_type,
                    required=f.required,
                    outcome="blank_no_answer",
                    section_heading=f.section_heading,
                )
                handled.add(f.field_id)

        # Call draft_answer once per required open-ended field (respecting max_llm_calls)
        prof = state["profile_summary"]
        for f in open_ended_required:
            if llm_calls_used >= max_llm_calls:
                report_entries[f.field_id] = FieldReportEntry(
                    field_id=f.field_id,
                    label=f.label,
                    field_type=f.field_type,
                    required=f.required,
                    outcome="blank_no_answer",
                    note="Per-session LLM call limit reached",
                    section_heading=f.section_heading,
                )
                handled.add(f.field_id)
                continue

            max_len = f.max_length or DEFAULT_DRAFT_MAX_LENGTH
            marker_prefix = f"{AI_DRAFT_MARKER}\n"
            draft_max = max(50, max_len - len(marker_prefix))
            draft_inp = DraftAnswerInput(
                question_label=f.label,
                max_length=draft_max,
                skills=prof.get("skills", []),
                experience_entries=prof.get("experience_entries", []),
                education=prof.get("education", []),
                projects=prof.get("projects", []),
                allowed_links=state.get("allowed_links", []),
                job_title=state["job_title"],
                job_company=state["job_company"],
                job_description=state.get("job_description"),
            )
            try:
                llm_calls_used += 1
                res = run_task(
                    "draft_answer",
                    draft_inp,
                    user,
                    session,
                    provider_override=provider_override,
                )
                marked_text = f"{marker_prefix}{res.data.draft}"
                decisions.append(
                    {"field": f, "action": "fill", "value": marked_text, "outcome": "ai_draft"}
                )
            except Exception as exc:
                logger.warning("draft_answer task failed: %s", exc)
                report_entries[f.field_id] = FieldReportEntry(
                    field_id=f.field_id,
                    label=f.label,
                    field_type=f.field_type,
                    required=f.required,
                    outcome="blank_no_answer",
                    note="AI draft failed validation",
                    section_heading=f.section_heading,
                )
                handled.add(f.field_id)

        return {
            **state,
            "decisions": decisions,
            "handled_field_ids": handled,
            "report_entries": report_entries,
            "llm_calls_used": llm_calls_used,
        }

    def fill_node(state: PrefillState) -> PrefillState:
        facade = facade_holder["facade"]
        results: dict[str, FillResult] = {}
        for dec in state.get("decisions", []):
            f: FormField = dec["field"]
            if dec["action"] == "upload_resume":
                res = facade.upload_resume(f, dec["value"])
            else:
                res = facade.fill_field(f, dec["value"])
            results[f.field_id] = res
        return {**state, "fill_results": results}

    def verify_node(state: PrefillState) -> PrefillState:
        facade = facade_holder["facade"]
        handled = set(state.get("handled_field_ids", set()))
        retry_counts = dict(state.get("retry_counts", {}))
        report_entries = dict(state.get("report_entries", {}))
        results = state.get("fill_results", {})

        has_retryable_failure = False
        for dec in state.get("decisions", []):
            f: FormField = dec["field"]
            res = results.get(f.field_id)
            if res and res.success:
                report_entries[f.field_id] = FieldReportEntry(
                    field_id=f.field_id,
                    label=f.label,
                    field_type=f.field_type,
                    required=f.required,
                    outcome=dec["outcome"],
                    section_heading=f.section_heading,
                )
                handled.add(f.field_id)
            else:
                tries = retry_counts.get(f.field_id, 0) + 1
                retry_counts[f.field_id] = tries
                if tries < 2:
                    # Allow 1 retry on next round
                    has_retryable_failure = True
                else:
                    report_entries[f.field_id] = FieldReportEntry(
                        field_id=f.field_id,
                        label=f.label,
                        field_type=f.field_type,
                        required=f.required,
                        outcome="fill_failed",
                        note=res.error if res and res.error else "Value did not stick",
                        section_heading=f.section_heading,
                    )
                    handled.add(f.field_id)

        # Check if new fields appeared dynamically after filling
        current_fields = facade.read_fields()
        known_ids = {f.field_id for f in state.get("fields", [])}
        new_fields_appeared = any(f.field_id not in known_ids for f in current_fields)

        can_continue = (
            (has_retryable_failure or new_fields_appeared)
            and state.get("round_num", 1) < max_rounds
        )
        return {
            **state,
            "handled_field_ids": handled,
            "retry_counts": retry_counts,
            "report_entries": report_entries,
            "should_continue": can_continue,
        }

    def route_after_verify(state: PrefillState) -> str:
        return "loop" if state.get("should_continue") else "finalize"

    def finalize_node(state: PrefillState) -> PrefillState:
        facade = facade_holder["facade"]
        artifact_dir = get_prefill_artifact_dir(user.id, output_dir=output_dir)
        stamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%d_%H%M%S")
        job_tag = str(state["job_id"])[:8] if state.get("job_id") else "untracked"

        screenshot_path: str | None = None
        if facade is not None:
            try:
                shot = facade.take_screenshot(artifact_dir / f"screenshot_{job_tag}_{stamp}.png")
                screenshot_path = str(shot)
            except Exception as exc:
                logger.warning("Could not take prefill screenshot: %s", exc)

        entries_list = list(state.get("report_entries", {}).values())
        summary = summarize_outcomes(entries_list)

        md = render_prefill_report_markdown(
            job_title=state["job_title"],
            job_company=state["job_company"],
            apply_link=state["apply_link"],
            platform=state["platform"],
            entries=entries_list,
            blocker=state.get("blocker", "none"),
            blocker_note=state.get("blocker_note", ""),
            missing_resume=state.get("missing_resume", False),
            screenshot_path=screenshot_path,
        )
        report_path = str(
            write_prefill_report(user.id, state.get("job_id"), md, output_dir=output_dir)
        )

        _upsert_application_record(
            session=session,
            user_id=user.id,
            job_id=state.get("job_id"),
            platform=state["platform"],
            summary=summary,
            report_path=report_path,
            screenshot_path=screenshot_path,
        )

        output_fn(f"\nPrefill finished for {state['job_title']} @ {state['job_company']}")
        output_fn(f"  Summary: {summary}")
        output_fn(f"  Report:  {report_path}")
        if screenshot_path:
            output_fn(f"  Shot:    {screenshot_path}")

        learned_keys: list[str] = []
        if interactive and state.get("blocker", "none") == "none":
            learned_keys = run_learning_step(
                session=session,
                user_id=user.id,
                entries=entries_list,
                input_fn=input_fn,
                output_fn=output_fn,
            )

        if interactive and facade is not None:
            facade.wait_for_user(
                "\nReview the form in the browser and submit manually if desired. "
                "Press Enter here when done to close the browser...",
                input_fn=input_fn,
            )

        return {
            **state,
            "summary": summary,
            "report_path": report_path,
            "screenshot_path": screenshot_path,
            "learned_keys": learned_keys,
        }

    # Build LangGraph StateGraph (no persistence, no checkpointing)
    graph = StateGraph(PrefillState)
    graph.add_node("load_context", load_context)
    graph.add_node("check_platform", check_platform)
    graph.add_node("cheat_sheet", cheat_sheet_node)
    graph.add_node("open_form", open_form_node)
    graph.add_node("wait_for_user", wait_for_captcha_node)
    graph.add_node("read_fields", read_fields_node)
    graph.add_node("decide_answers", decide_answers_node)
    graph.add_node("fill", fill_node)
    graph.add_node("verify", verify_node)
    graph.add_node("finalize", finalize_node)

    graph.set_entry_point("load_context")
    graph.add_edge("load_context", "check_platform")
    graph.add_conditional_edges(
        "check_platform",
        route_platform,
        {"supported": "open_form", "unsupported": "cheat_sheet"},
    )
    graph.add_edge("cheat_sheet", END)
    graph.add_conditional_edges(
        "open_form",
        route_after_open,
        {"captcha": "wait_for_user", "blocked": "finalize", "ok": "read_fields"},
    )
    graph.add_edge("wait_for_user", "read_fields")
    graph.add_edge("read_fields", "decide_answers")
    graph.add_edge("decide_answers", "fill")
    graph.add_edge("fill", "verify")
    graph.add_conditional_edges(
        "verify",
        route_after_verify,
        {"loop": "read_fields", "finalize": "finalize"},
    )
    graph.add_edge("finalize", END)

    app = graph.compile()
    try:
        return app.invoke({})
    finally:
        facade = facade_holder.get("facade")
        if facade is not None:
            facade.close()
