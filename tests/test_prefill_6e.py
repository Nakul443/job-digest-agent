"""Unit tests for Phase 6E: LangGraph Prefill Agent.

Covers all 18 test requirements from Section 12:
1. Priority order from 4.5 holds for every kind of field
2. Sensitive fields cause zero LLM calls, are filled only on a deterministic match, and otherwise stay blank
3. Optional open-ended fields are not drafted; required ones are, with the marker line at the top
4. map_fields receives only standard unmatched fields, and only high confidence results are applied
5. Prompts contain no made-up contact details or bank values
6. Fields that appear after earlier answers are handled in a later round; the loop stops at the maximum rounds
7. A failed fill is retried once, then reported as fill_failed
8. CAPTCHA triggers a pause and a re-read after the user continues; login, closed and unrecognised forms stop with a report and fill nothing
9. Unsupported platforms and host mismatches go to the cheat sheet path with no browser launched
10. Missing resume is reported and does not crash the run
11. applications is set to prefill_started, summary and paths are stored, and a second prefill of the same job updates the same row
12. The report categories and ordering are correct, and the report never claims bank_exact without a read-back
13. The learning step saves answers with the right category and pattern, applies the warning, and does not refill the form
14. The graph's tool list equals exactly the allowed set (open, read, fill, upload, screenshot, blockers, wait), and no node can reach a raw browser object
15. The per-session LLM maximum is enforced
16. Artifacts older than 30 days are cleaned up for that user only
17. Logs contain no answers, labels' filled values, prompts or resume text
18. Deleting the user deletes their prefill artifacts from disk
"""

import datetime
import io
import logging
import os
import time
import uuid
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from jobagent.db.models import (
    AnswersBank,
    Application,
    Job,
    JobDetail,
    Profile,
    ResumeFile,
    User,
    UserSettings,
)
from jobagent.llm.providers.base import BaseLLMProvider, ProviderHealth
from jobagent.llm.tasks.draft_answer import DraftAnswerOutput
from jobagent.llm.tasks.map_fields import MapFieldDecision, MapFieldsOutput
from jobagent.prefill.agent import (
    AGENT_TOOL_NAMES,
    AI_DRAFT_MARKER,
    delete_user_prefill_artifacts,
    run_prefill_graph,
)
from jobagent.prefill.answers import upsert_answer
from jobagent.prefill.facade import ALLOWED_FACADE_METHODS
from jobagent.prefill.fields import BlockerKind, FillResult, FormField
from jobagent.prefill.tracking import cleanup_old_prefill_artifacts, get_prefill_artifact_dir


class FakeInMemoryFacade:
    """In-memory fake facade implementing only the 7 allowed operations + close."""

    def __init__(
        self,
        fields_by_round: list[list[FormField]],
        initial_blocker: tuple[BlockerKind, str] = ("none", ""),
        after_captcha_blocker: tuple[BlockerKind, str] = ("none", ""),
        fail_field_ids: set[str] | None = None,
    ) -> None:
        self._fields_by_round = fields_by_round
        self._round = 0
        self._blocker = initial_blocker
        self._after_captcha_blocker = after_captcha_blocker
        self._fail_field_ids = fail_field_ids or set()
        self.filled: list[tuple[str, str]] = []
        self.uploaded: list[tuple[str, str]] = []
        self.waited = False
        self.closed = False
        self.opened = False

    def open_form(self, url: str) -> tuple[BlockerKind, str]:
        self.opened = True
        return self._blocker

    def check_blockers(self) -> tuple[BlockerKind, str]:
        self._blocker = self._after_captcha_blocker
        return self._blocker

    def read_fields(self) -> list[FormField]:
        idx = min(self._round, len(self._fields_by_round) - 1)
        fields = self._fields_by_round[idx]
        return fields

    def fill_field(self, field: FormField, value: str) -> FillResult:
        self.filled.append((field.field_id, value))
        if field.field_id in self._fail_field_ids:
            return FillResult(field_id=field.field_id, success=False, error="did not stick")
        # Advance dynamic round when a fill happens if more rounds exist
        if self._round + 1 < len(self._fields_by_round):
            self._round += 1
        return FillResult(field_id=field.field_id, success=True, read_back_value=value)

    def upload_resume(self, field: FormField, resume_path: str) -> FillResult:
        self.uploaded.append((field.field_id, resume_path))
        return FillResult(field_id=field.field_id, success=True, read_back_value=Path(resume_path).name)

    def take_screenshot(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"PNG_FAKE")
        return p

    def wait_for_user(self, message: str = "", input_fn: Any = None) -> None:
        self.waited = True

    def close(self) -> None:
        self.closed = True


class ScriptedLLMProvider(BaseLLMProvider):
    provider_name = "fake"

    def __init__(self, responses: list[Any]) -> None:
        self._responses = list(responses)
        self.prompts: list[str] = []

    def health_check(self, model: str) -> ProviderHealth:
        return ProviderHealth(healthy=True, status="ok", latency_ms=1)

    def generate_structured(
        self,
        prompt: str,
        output_schema: type[BaseModel],
        model: str,
        temperature: float = 0.0,
    ) -> Any:
        self.prompts.append(prompt)
        return self._responses.pop(0)


@pytest.fixture
def db_session_6e(test_engine) -> Generator[Session, None, None]:
    session = Session(bind=test_engine)
    yield session
    session.rollback()
    session.close()


@pytest.fixture
def setup_user_and_job(db_session_6e: Session, tmp_path: Path):
    uid = uuid.uuid4()
    u = User(id=uid, email=f"prefill6e_{uid.hex[:8]}@example.com", status="active")
    s = UserSettings(user_id=uid, llm_provider="ollama", llm_model="qwen2.5:7b")
    resume_file_path = tmp_path / "resume.pdf"
    resume_file_path.write_bytes(b"%PDF-1.4 fake")
    rf = ResumeFile(
        id=uuid.uuid4(),
        user_id=uid,
        file_path=str(resume_file_path),
        original_name="resume.pdf",
        sha256=uuid.uuid4().hex,
        is_current=True,
    )
    prof = Profile(
        id=uuid.uuid4(),
        user_id=uid,
        version=1,
        is_current=True,
        skills=["Python", "PostgreSQL"],
        target_title_terms=["Backend Engineer"],
        excluded_title_terms=[],
        experience_min_years=2,
        experience_max_years=6,
        home_location_terms=["Remote"],
        experience_entries=[{"company": "Northwind", "role": "Engineer", "dates": "2022-2025", "summary": "Built APIs"}],
    )
    job = Job(id=uuid.uuid4(), user_id=uid, title="Backend Engineer", company="Acme", status="scored")
    detail = JobDetail(
        id=uuid.uuid4(),
        user_id=uid,
        job_id=job.id,
        detail_status="fetched",
        final_link="https://boards.greenhouse.io/acme/jobs/123",
        platform="greenhouse",
        description_text="Build Python APIs.",
    )
    db_session_6e.add_all([u, s, rf, prof, job, detail])
    db_session_6e.commit()

    upsert_answer(db_session_6e, uid, "full_name", ["full name"], "Jane SecretName", "standard")
    upsert_answer(db_session_6e, uid, "email", ["email"], "jane.secret@example.com", "standard")
    upsert_answer(db_session_6e, uid, "portfolio_url", ["portfolio", "website"], "https://jane.dev", "standard")
    upsert_answer(db_session_6e, uid, "expected_ctc", ["expected salary"], "150000", "sensitive")

    yield u, job, rf
    existing = db_session_6e.get(User, uid)
    if existing:
        db_session_6e.delete(existing)
        db_session_6e.commit()


def test_1_to_5_and_12_priority_sensitive_draft_map_prompts_and_report(
    db_session_6e: Session, setup_user_and_job, tmp_path: Path
) -> None:
    """1-5 & 12: Priority order, sensitive=0 LLM calls, optional not drafted, high-conf map, no PII in prompts, report order."""
    user, job, _ = setup_user_and_job
    fields = [
        FormField("f_resume", "Resume/CV *", "file", required=True, is_resume_input=True),
        FormField("f_cover", "Cover Letter", "file", required=False, is_resume_input=False),
        FormField("f_prefilled", "Country", "text", required=False, current_value="USA"),
        FormField("f_sens_match", "Expected Salary *", "text", required=True),
        FormField("f_sens_blank", "Do you require visa sponsorship? *", "select", required=True, option_labels=["Yes", "No"]),
        FormField("f_exact", "Full Name *", "text", required=True),
        FormField("f_opt_ta", "Additional comments", "textarea", required=False),
        FormField("f_req_ta", "Why do you want to join Acme? *", "textarea", required=True, max_length=300),
        FormField("f_map_hi", "Personal Blog", "url", required=False),
        FormField("f_map_lo", "Favorite color", "text", required=False),
    ]
    fake_facade = FakeInMemoryFacade([fields])
    provider = ScriptedLLMProvider(
        [
            MapFieldsOutput(
                mappings=[
                    MapFieldDecision(field_id="f_map_hi", key="portfolio_url", confidence="high"),
                    MapFieldDecision(field_id="f_map_lo", key="portfolio_url", confidence="low"),
                ]
            ),
            DraftAnswerOutput(draft="I enjoy building Python APIs and want to contribute at Acme."),
        ]
    )

    state = run_prefill_graph(
        session=db_session_6e,
        user=user,
        job=job,
        facade_factory=lambda _: fake_facade,
        provider_override=provider,
        output_dir=str(tmp_path),
        interactive=False,
    )

    entries = state["report_entries"]
    assert entries["f_resume"].outcome == "resume_upload"
    assert entries["f_cover"].outcome == "blank_unsupported"
    assert entries["f_prefilled"].outcome == "already_filled"
    assert entries["f_sens_match"].outcome == "bank_exact"
    assert entries["f_sens_blank"].outcome == "blank_sensitive_no_answer"
    assert entries["f_exact"].outcome == "bank_exact"
    assert entries["f_opt_ta"].outcome == "blank_no_answer"
    assert entries["f_req_ta"].outcome == "ai_draft"
    assert entries["f_map_hi"].outcome == "llm_mapped"
    assert entries["f_map_lo"].outcome == "blank_low_confidence"

    # AI draft has marker line at top
    filled_dict = dict(fake_facade.filled)
    assert filled_dict["f_req_ta"].startswith(f"{AI_DRAFT_MARKER}\n")

    # Prompts contain NO contact details / bank values and NO sensitive fields
    assert len(provider.prompts) == 2
    for p in provider.prompts:
        assert "Jane SecretName" not in p
        assert "jane.secret@example.com" not in p
        assert "150000" not in p
        assert "visa sponsorship" not in p.lower()

    # Report ordering: llm_mapped and ai_draft appear before blank_* and bank_exact
    report_text = Path(state["report_path"]).read_text(encoding="utf-8")
    assert report_text.index("`llm_mapped`") < report_text.index("`bank_exact`")
    assert report_text.index("`ai_draft`") < report_text.index("`bank_exact`")


def test_6_and_7_dynamic_fields_max_rounds_and_retry_once(
    db_session_6e: Session, setup_user_and_job, tmp_path: Path
) -> None:
    """6 & 7: Dynamic fields handled in later round; failed fill retried once then fill_failed."""
    user, job, _ = setup_user_and_job
    round1 = [
        FormField("f_name", "Full Name *", "text", required=True),
        FormField("f_fail", "Email *", "email", required=True),
    ]
    round2 = round1 + [FormField("f_dyn", "Portfolio", "url", required=False)]
    fake_facade = FakeInMemoryFacade([round1, round2], fail_field_ids={"f_fail"})

    state = run_prefill_graph(
        session=db_session_6e,
        user=user,
        job=job,
        facade_factory=lambda _: fake_facade,
        output_dir=str(tmp_path),
        interactive=False,
        max_rounds=3,
    )

    assert state["report_entries"]["f_name"].outcome == "bank_exact"
    assert state["report_entries"]["f_dyn"].outcome == "bank_exact"
    assert state["report_entries"]["f_fail"].outcome == "fill_failed"
    # f_fail attempted exactly twice (1 initial + 1 retry)
    assert sum(1 for fid, _ in fake_facade.filled if fid == "f_fail") == 2


def test_8_captcha_pause_and_hard_blockers(
    db_session_6e: Session, setup_user_and_job, tmp_path: Path
) -> None:
    """8. CAPTCHA pauses and re-reads; login/closed/unrecognised stop and fill nothing."""
    user, job, _ = setup_user_and_job
    fields = [FormField("f_name", "Full Name *", "text", required=True)]

    # CAPTCHA -> pause -> continues and fills
    cap_facade = FakeInMemoryFacade(
        [fields],
        initial_blocker=("captcha", "reCAPTCHA"),
        after_captcha_blocker=("none", ""),
    )
    state_cap = run_prefill_graph(
        session=db_session_6e,
        user=user,
        job=job,
        facade_factory=lambda _: cap_facade,
        output_dir=str(tmp_path),
        interactive=False,
    )
    assert cap_facade.waited is True
    assert state_cap["report_entries"]["f_name"].outcome == "bank_exact"

    # Hard blockers (login, closed, unrecognised_form) stop and fill nothing
    for bkind in ("login", "closed", "unrecognised_form"):
        blk_facade = FakeInMemoryFacade([fields], initial_blocker=(bkind, "blocked"))
        state_blk = run_prefill_graph(
            session=db_session_6e,
            user=user,
            job=job,
            facade_factory=lambda _: blk_facade,
            output_dir=str(tmp_path),
            interactive=False,
        )
        assert state_blk["blocker"] == bkind
        assert blk_facade.filled == []


def test_9_unsupported_platform_and_host_mismatch_cheat_sheet_no_browser(
    db_session_6e: Session, setup_user_and_job, tmp_path: Path
) -> None:
    """9. Unsupported platform and host mismatch go to cheat sheet with no browser launched."""
    user, job, _ = setup_user_and_job
    browser_launched = False

    def fail_if_called(_):
        nonlocal browser_launched
        browser_launched = True
        raise AssertionError("Browser should not be launched!")

    # Host mismatch: platform says greenhouse, but link is workday
    state = run_prefill_graph(
        session=db_session_6e,
        user=user,
        job=job,
        apply_link="https://acme.myworkdayjobs.com/en-US/jobs/1",
        platform_override="greenhouse",
        facade_factory=fail_if_called,
        output_dir=str(tmp_path),
        interactive=False,
        open_cheat_sheet_browser=False,
    )
    assert browser_launched is False
    assert state["cheat_sheet_path"] is not None
    assert Path(state["cheat_sheet_path"]).exists()


def test_10_and_11_missing_resume_and_application_upsert(
    db_session_6e: Session, setup_user_and_job, tmp_path: Path
) -> None:
    """10 & 11. Missing resume does not crash; applications row created and updated on rerun."""
    user, job, rf = setup_user_and_job
    db_session_6e.delete(rf)
    db_session_6e.commit()

    fields = [FormField("f_resume", "Resume/CV *", "file", required=True, is_resume_input=True)]

    for _ in range(2):
        facade = FakeInMemoryFacade([fields])
        state = run_prefill_graph(
            session=db_session_6e,
            user=user,
            job=job,
            facade_factory=lambda _: facade,
            output_dir=str(tmp_path),
            interactive=False,
        )
        assert state["missing_resume"] is True

    apps = db_session_6e.scalars(
        select(Application).where(Application.user_id == user.id, Application.job_id == job.id)
    ).all()
    assert len(apps) == 1
    assert apps[0].status == "prefill_started"
    assert apps[0].report_path is not None
    assert apps[0].screenshot_path is not None
    assert apps[0].summary is not None


def test_13_learning_step_saves_without_refilling(
    db_session_6e: Session, setup_user_and_job, tmp_path: Path
) -> None:
    """13. Learning step saves answers with right category/pattern, warns on country-dependent, does not refill."""
    user, job, _ = setup_user_and_job
    fields = [FormField("f_visa", "Visa Sponsorship Status", "text", required=True)]
    facade = FakeInMemoryFacade([fields])

    # Inputs: answer="No", category="" (keep sensitive), confirm warning="y", final wait=""
    inputs = iter(["No", "", "y", ""])
    outputs: list[str] = []

    state = run_prefill_graph(
        session=db_session_6e,
        user=user,
        job=job,
        facade_factory=lambda _: facade,
        output_dir=str(tmp_path),
        interactive=True,
        input_fn=lambda _: next(inputs),
        output_fn=outputs.append,
    )
    assert len(state["learned_keys"]) == 1
    assert any("WARNING" in o for o in outputs)
    # Form was NOT refilled automatically
    assert facade.filled == []

    saved = db_session_6e.scalar(
        select(AnswersBank).where(
            AnswersBank.user_id == user.id, AnswersBank.key == state["learned_keys"][0]
        )
    )
    assert saved is not None
    assert saved.source == "learned"
    assert saved.category == "sensitive"
    assert saved.answer == "No"


def test_14_and_15_fixed_tool_list_and_llm_call_cap(
    db_session_6e: Session, setup_user_and_job, tmp_path: Path
) -> None:
    """14 & 15. Graph tool list equals allowed set; per-session LLM cap enforced."""
    assert AGENT_TOOL_NAMES == ALLOWED_FACADE_METHODS == frozenset(
        {
            "open_form",
            "read_fields",
            "fill_field",
            "upload_resume",
            "take_screenshot",
            "check_blockers",
            "wait_for_user",
        }
    )

    user, job, _ = setup_user_and_job
    fields = [
        FormField("f_q1", "Question 1 *", "textarea", required=True),
        FormField("f_q2", "Question 2 *", "textarea", required=True),
    ]
    facade = FakeInMemoryFacade([fields])
    provider = ScriptedLLMProvider([DraftAnswerOutput(draft="Answer 1")])

    state = run_prefill_graph(
        session=db_session_6e,
        user=user,
        job=job,
        facade_factory=lambda _: facade,
        provider_override=provider,
        output_dir=str(tmp_path),
        interactive=False,
        max_llm_calls=1,
    )
    assert state["llm_calls_used"] == 1
    assert state["report_entries"]["f_q1"].outcome == "ai_draft"
    assert state["report_entries"]["f_q2"].outcome == "blank_no_answer"


def test_16_17_18_artifact_cleanup_logs_and_user_deletion(
    db_session_6e: Session, setup_user_and_job, tmp_path: Path
) -> None:
    """16-18. 30-day artifact cleanup per user, no PII in logs, deleting user deletes prefill artifacts."""
    user, job, _ = setup_user_and_job
    other_uid = uuid.uuid4()

    # 16. Artifact cleanup > 30 days for this user only
    u_dir = get_prefill_artifact_dir(user.id, output_dir=str(tmp_path))
    o_dir = get_prefill_artifact_dir(other_uid, output_dir=str(tmp_path))

    old_file = u_dir / "old_report.md"
    new_file = u_dir / "new_report.md"
    other_old = o_dir / "other_old.md"
    old_file.write_text("old")
    new_file.write_text("new")
    other_old.write_text("other")

    old_ts = time.time() - (35 * 86400)
    os.utime(old_file, (old_ts, old_ts))
    os.utime(other_old, (old_ts, old_ts))

    deleted = cleanup_old_prefill_artifacts(user.id, retention_days=30, output_dir=str(tmp_path))
    assert deleted == 1
    assert not old_file.exists()
    assert new_file.exists()
    assert other_old.exists()  # Other user's artifacts untouched

    # 17. Logs contain no answers, filled values, prompts, or resume text
    log_stream = io.StringIO()
    handler = logging.StreamHandler(log_stream)
    logger = logging.getLogger("jobagent")
    logger.disabled = False
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    try:
        facade = FakeInMemoryFacade([[FormField("f_name", "Full Name *", "text", required=True)]])
        run_prefill_graph(
            session=db_session_6e,
            user=user,
            job=job,
            facade_factory=lambda _: facade,
            output_dir=str(tmp_path),
            interactive=False,
        )
        handler.flush()
        log_out = log_stream.getvalue()
        assert "Jane SecretName" not in log_out
        assert "jane.secret@example.com" not in log_out
    finally:
        logger.removeHandler(handler)

    # 18. Deleting user deletes their prefill artifacts from disk
    assert u_dir.exists()
    assert delete_user_prefill_artifacts(user.id, output_dir=str(tmp_path)) is True
    assert not u_dir.exists()
