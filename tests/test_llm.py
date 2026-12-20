"""Unit and integration tests for Sub-phase 4A: LLM Provider Interface + Ollama Adapter."""

import datetime
import os
import re
import uuid
from collections.abc import Generator
from typing import Any, TypeVar
from unittest.mock import MagicMock, patch

import pytest
from pydantic import BaseModel, ValidationError
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session, sessionmaker

from jobagent.cli import handle_llm_check
from jobagent.db.models import LLMCall, Run, User, UserSettings
from jobagent.llm.exceptions import (
    DailyCapReachedError,
    InvalidOutputError,
    LLMError,
    ModelNotFoundError,
    ProviderUnreachableError,
)
from jobagent.llm.interface import (
    LLMResult,
    get_provider,
    health_check,
    register_provider,
    run_task,
)
from jobagent.llm.providers.base import BaseLLMProvider, ProviderHealth
from jobagent.llm.providers.ollama_provider import OllamaProvider
from jobagent.llm.tasks.parse_resume import (
    ParseResumeInput,
    ParseResumeOutput,
    ParseResumeResult,
    ParsedSkill,
    build_parse_resume_prompt,
    check_parse_resume_content,
)
from jobagent.llm.tasks.score_job import (
    MAX_JOB_TEXT_CHARS,
    MAX_MISSING_SKILLS,
    MAX_REASON_CHARS,
    ScoreJobInput,
    ScoreJobOutput,
    build_score_job_prompt,
    check_score_job_content,
)

T = TypeVar("T", bound=BaseModel)


# --- FAKE PROVIDER FOR TESTING (No real model calls) ---
class FakeLLMProvider(BaseLLMProvider):
    """Fake LLM provider for deterministic offline testing."""

    provider_name: str = "fake"
    pacing_seconds: float = 0.0

    def __init__(
        self,
        canned_responses: list[Any] | None = None,
        unreachable: bool = False,
        health: ProviderHealth | None = None,
    ) -> None:
        self.canned_responses = list(canned_responses) if canned_responses else []
        self.unreachable = unreachable
        self._health = health or ProviderHealth(
            healthy=True, status="ok", message="Fake provider healthy", latency_ms=10
        )
        self.call_count: int = 0

    def generate_structured(
        self,
        prompt: str,
        output_schema: type[T],
        model: str,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        timeout: float = 60.0,
    ) -> T:
        self.call_count += 1
        if self.unreachable:
            raise ProviderUnreachableError("Fake provider connection refused")

        if not self.canned_responses:
            raise InvalidOutputError("No canned response available")

        resp = self.canned_responses.pop(0)
        if isinstance(resp, Exception):
            raise resp
        if isinstance(resp, output_schema):
            return resp
        if isinstance(resp, dict):
            try:
                return output_schema.model_validate(resp)
            except (ValidationError, ValueError) as err:
                raise InvalidOutputError(f"Validation failed: {err}") from err
        raise InvalidOutputError(f"Canned response cannot be validated: {resp}")

    def health_check(self, model: str, timeout: float = 10.0) -> ProviderHealth:
        if self.unreachable:
            return ProviderHealth(
                healthy=False,
                status="unreachable",
                message="Cannot connect to fake service",
                latency_ms=15,
            )
        return self._health


@pytest.fixture
def db_session_4a(test_engine: Engine) -> Generator[Session, None, None]:
    """Provide a database session rolled back after each test."""
    connection = test_engine.connect()
    transaction = connection.begin()
    session_factory = sessionmaker(bind=connection, autoflush=False, autocommit=False)
    session = session_factory()

    try:
        yield session
    finally:
        session.close()
        if transaction.is_active:
            transaction.rollback()
        connection.close()


@pytest.fixture
def llm_user(db_session_4a: Session) -> User:
    """Create a sample user with settings for LLM tests."""
    user = User(id=uuid.uuid4(), email=f"llm_{uuid.uuid4().hex[:6]}@example.com")
    settings = UserSettings(
        user_id=user.id,
        llm_provider="fake",
        llm_model="test-model",
        daily_llm_call_cap=5,
    )
    db_session_4a.add_all([user, settings])
    db_session_4a.commit()
    return user


@pytest.fixture
def sample_score_input() -> ScoreJobInput:
    """Create a standard ScoreJobInput object."""
    return ScoreJobInput(
        job_title="Senior Python Developer",
        company="Acme Corp",
        location="Remote",
        job_text="Looking for a Python and Docker expert with 4 years experience. Visa sponsorship available.",
        profile_summary={
            "skills": [
                {"name": "Python", "aliases": ["Py"]},
                {"name": "Docker", "aliases": []},
                {"name": "React", "aliases": []},
            ],
            "target_title_terms": ["Python Developer", "Backend"],
            "experience_min_years": 3,
            "experience_max_years": 6,
            "home_location_terms": ["Remote"],
            "needs_sponsorship_abroad": False,
        },
    )


# --- REQUIREMENT 1: Valid reply returned with provider and model attached ---
def test_valid_reply_returned_with_metadata(
    db_session_4a: Session, llm_user: User, sample_score_input: ScoreJobInput
) -> None:
    valid_output = ScoreJobOutput(
        fit_score=85,
        reason="Good match on Python and Docker.",
        experience_required="4 years",
        matched_skills=["Python", "Docker"],
        missing_skills=[],
        sponsorship="yes",
        confidence="high",
    )
    fake_provider = FakeLLMProvider(canned_responses=[valid_output])

    result = run_task(
        task="score_job",
        input_data=sample_score_input,
        user=llm_user,
        session=db_session_4a,
        provider_override=fake_provider,
    )

    assert isinstance(result, LLMResult)
    assert result.provider == "fake"
    assert result.model == "test-model"
    assert result.data.fit_score == 85
    assert result.data.matched_skills == ["Python", "Docker"]
    assert result.latency_ms is not None


# --- REQUIREMENT 2: Invalid reply triggers exactly one retry, then fails cleanly ---
def test_invalid_reply_triggers_one_retry_then_fails(
    db_session_4a: Session, llm_user: User, sample_score_input: ScoreJobInput
) -> None:
    # Two invalid outputs (e.g. empty reason)
    invalid_1 = InvalidOutputError("Malformed output 1")
    invalid_2 = InvalidOutputError("Malformed output 2")
    fake_provider = FakeLLMProvider(canned_responses=[invalid_1, invalid_2])

    with pytest.raises(InvalidOutputError) as exc_info:
        run_task(
            task="score_job",
            input_data=sample_score_input,
            user=llm_user,
            session=db_session_4a,
            provider_override=fake_provider,
        )
    assert "failed with invalid output after retry" in str(exc_info.value)
    assert fake_provider.call_count == 2

    # Check llm_calls records both attempts as invalid_output
    calls = (
        db_session_4a.execute(
            select(LLMCall)
            .where(LLMCall.user_id == llm_user.id)
            .order_by(LLMCall.attempt)
        )
        .scalars()
        .all()
    )
    assert len(calls) == 2
    assert calls[0].attempt == 1
    assert calls[0].status == "invalid_output"
    assert calls[1].attempt == 2
    assert calls[1].status == "invalid_output"


def test_invalid_reply_recovers_on_retry(
    db_session_4a: Session, llm_user: User, sample_score_input: ScoreJobInput
) -> None:
    # First fails, second succeeds
    valid_output = ScoreJobOutput(
        fit_score=90,
        reason="Recovered on attempt 2.",
        matched_skills=["Python"],
        missing_skills=[],
        sponsorship="unknown",
        confidence="high",
    )
    fake_provider = FakeLLMProvider(
        canned_responses=[InvalidOutputError("Bad JSON on attempt 1"), valid_output]
    )

    result = run_task(
        task="score_job",
        input_data=sample_score_input,
        user=llm_user,
        session=db_session_4a,
        provider_override=fake_provider,
    )
    assert fake_provider.call_count == 2
    assert result.data.fit_score == 90

    calls = (
        db_session_4a.execute(
            select(LLMCall)
            .where(LLMCall.user_id == llm_user.id)
            .order_by(LLMCall.attempt)
        )
        .scalars()
        .all()
    )
    assert len(calls) == 2
    assert calls[0].attempt == 1
    assert calls[0].status == "invalid_output"
    assert calls[1].attempt == 2
    assert calls[1].status == "ok"


# --- REQUIREMENT 3: A reply that is valid JSON but breaks the schema is rejected ---
def test_valid_json_breaking_schema_is_rejected(
    db_session_4a: Session, llm_user: User, sample_score_input: ScoreJobInput
) -> None:
    # Valid dict but missing required field 'confidence' and invalid fit_score type
    broken_payload = {
        "fit_score": "not_an_int",
        "reason": "missing fields",
    }
    fake_provider = FakeLLMProvider(canned_responses=[broken_payload, broken_payload])

    with pytest.raises(InvalidOutputError):
        run_task(
            task="score_job",
            input_data=sample_score_input,
            user=llm_user,
            session=db_session_4a,
            provider_override=fake_provider,
        )


# --- REQUIREMENT 4: llm_calls records each attempt with status and latency, and NO prompt/response content ---
def test_llm_calls_records_metadata_without_content(
    db_session_4a: Session, llm_user: User, sample_score_input: ScoreJobInput
) -> None:
    valid_output = ScoreJobOutput(
        fit_score=80,
        reason="Good fit.",
        matched_skills=["Python"],
        missing_skills=[],
        sponsorship="unknown",
        confidence="high",
    )
    fake_provider = FakeLLMProvider(canned_responses=[valid_output])

    run_task(
        task="score_job",
        input_data=sample_score_input,
        user=llm_user,
        session=db_session_4a,
        provider_override=fake_provider,
    )

    call = (
        db_session_4a.execute(select(LLMCall).where(LLMCall.user_id == llm_user.id))
        .scalars()
        .first()
    )
    assert call is not None
    assert call.task == "score_job"
    assert call.provider == "fake"
    assert call.model == "test-model"
    assert call.status == "ok"
    assert call.attempt == 1
    assert call.latency_ms is not None

    # Inspect columns on LLMCall table - ensure no content columns exist
    column_names = [c.name for c in LLMCall.__table__.columns]
    assert "prompt" not in column_names
    assert "response" not in column_names
    assert "content" not in column_names
    assert "job_text" not in column_names
    assert "resume_text" not in column_names


# --- REQUIREMENT 5: The cap blocks further score_job calls once reached, does not affect parse_resume or health checks ---
def test_daily_cap_blocks_score_job_but_allows_other_tasks(
    db_session_4a: Session, llm_user: User, sample_score_input: ScoreJobInput
) -> None:
    # Set cap to 2
    llm_user.settings.daily_llm_call_cap = 2
    db_session_4a.commit()

    run = Run(
        id=uuid.uuid4(),
        user_id=llm_user.id,
        run_date=datetime.date.today(),
        status="running",
    )
    db_session_4a.add(run)
    db_session_4a.commit()

    def make_valid_score():
        return ScoreJobOutput(
            fit_score=75,
            reason="Match",
            matched_skills=["Python"],
            missing_skills=[],
            sponsorship="unknown",
            confidence="high",
        )

    fake_provider = FakeLLMProvider(
        canned_responses=[make_valid_score(), make_valid_score(), make_valid_score()]
    )

    # 1st call -> OK
    run_task(
        "score_job",
        sample_score_input,
        llm_user,
        db_session_4a,
        run=run,
        provider_override=fake_provider,
    )
    # 2nd call -> OK
    run_task(
        "score_job",
        sample_score_input,
        llm_user,
        db_session_4a,
        run=run,
        provider_override=fake_provider,
    )

    # 3rd score_job call -> reaches cap (cap=2)
    with pytest.raises(DailyCapReachedError) as exc_info:
        run_task(
            "score_job",
            sample_score_input,
            llm_user,
            db_session_4a,
            run=run,
            provider_override=fake_provider,
        )
    assert "Daily LLM call cap (2) reached" in str(exc_info.value)

    # BUT parse_resume must not be blocked by the cap!
    resume_input = ParseResumeInput(
        resume_text="Backend engineer with Python experience."
    )
    resume_output = ParseResumeOutput(
        skills=[ParsedSkill(name="Python", aliases=[])],
        experience_entries=[],
        education=[],
        projects=[],
        links=[],
    )
    fake_provider_resume = FakeLLMProvider(canned_responses=[resume_output])
    resume_res = run_task(
        "parse_resume",
        resume_input,
        llm_user,
        db_session_4a,
        run=run,
        provider_override=fake_provider_resume,
    )
    assert isinstance(resume_res.data, ParseResumeResult)
    assert resume_res.data.output.skills[0].name == "Python"

    # AND health_check must not be blocked by the cap!
    health = health_check(llm_user, db_session_4a, provider_override=fake_provider)
    assert health.healthy is True


# --- REQUIREMENT 6: A provider that is unreachable raises the clear exception ---
def test_unreachable_provider_raises_clear_exception(
    db_session_4a: Session, llm_user: User, sample_score_input: ScoreJobInput
) -> None:
    fake_unreachable = FakeLLMProvider(unreachable=True)

    with pytest.raises(ProviderUnreachableError) as exc_info:
        run_task(
            task="score_job",
            input_data=sample_score_input,
            user=llm_user,
            session=db_session_4a,
            provider_override=fake_unreachable,
        )
    assert "connection refused" in str(exc_info.value)


# --- REQUIREMENT 7: Health check reports missing model and unreachable server differently ---
def test_health_check_reports_missing_model_and_unreachable_differently() -> None:
    # 1. Unreachable server test
    with patch("ollama.Client") as mock_client_cls:
        mock_instance = MagicMock()
        mock_instance.list.side_effect = ConnectionError("Connection refused")
        mock_client_cls.return_value = mock_instance

        provider = OllamaProvider(host="http://localhost:11434")
        health = provider.health_check("qwen2.5:7b")
        assert health.healthy is False
        assert health.status == "unreachable"
        assert "Ollama not running" in health.message

    # 2. Missing model test (server reachable, but model not present)
    with patch("ollama.Client") as mock_client_cls:
        mock_instance = MagicMock()
        mock_model_1 = MagicMock()
        mock_model_1.model = "llama3:latest"
        mock_model_1.name = "llama3:latest"

        mock_resp = MagicMock()
        mock_resp.models = [mock_model_1]
        mock_instance.list.return_value = mock_resp
        mock_client_cls.return_value = mock_instance

        provider = OllamaProvider(host="http://localhost:11434")
        health = provider.health_check("qwen2.5:7b")
        assert health.healthy is False
        assert health.status == "model_not_found"
        assert "not found in Ollama" in health.message
        assert "ollama pull qwen2.5:7b" in health.message


# --- REQUIREMENT 8: No other module imports the provider libraries ---
def test_no_other_module_imports_provider_libraries() -> None:
    """Scan all project Python files in src/jobagent to ensure only ollama_provider.py imports ollama."""
    project_src = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "src", "jobagent")
    )
    ollama_pattern = re.compile(
        r"^\s*(?:import\s+ollama|from\s+ollama\b)", re.MULTILINE
    )
    gemini_pattern = re.compile(
        r"^\s*(?:import\s+google[._]genai|from\s+google[._]genai\b)", re.MULTILINE
    )

    for root, _, files in os.walk(project_src):
        for file in files:
            if not file.endswith(".py"):
                continue
            file_path = os.path.join(root, file)
            rel_path = os.path.relpath(file_path, project_src)

            # Allowed files
            if rel_path == "llm/providers/ollama_provider.py":
                continue
            if rel_path == "llm/providers/gemini_provider.py":
                continue

            with open(file_path, "r", encoding="utf-8") as f:
                content = f.read()

            assert not ollama_pattern.search(content), (
                f"Forbidden import of ollama found in {rel_path}"
            )
            assert not gemini_pattern.search(content), (
                f"Forbidden import of google-genai found in {rel_path}"
            )


# --- REQUIREMENT 9: Deleting the user deletes their llm_calls ---
def test_delete_user_cascades_to_llm_calls(db_session_4a: Session) -> None:
    user = User(id=uuid.uuid4(), email=f"cascade_{uuid.uuid4().hex[:6]}@example.com")
    db_session_4a.add(user)
    db_session_4a.commit()

    call1 = LLMCall(
        user_id=user.id,
        task="score_job",
        provider="fake",
        model="m",
        status="ok",
        attempt=1,
    )
    call2 = LLMCall(
        user_id=user.id,
        task="health_check",
        provider="fake",
        model="m",
        status="ok",
        attempt=1,
    )
    db_session_4a.add_all([call1, call2])
    db_session_4a.commit()

    # Assert 2 rows present
    count = db_session_4a.scalar(
        select(func.count(LLMCall.id)).where(LLMCall.user_id == user.id)
    )
    assert count == 2

    # Delete user
    db_session_4a.delete(user)
    db_session_4a.commit()

    # Assert 0 rows remain
    remaining = db_session_4a.scalar(
        select(func.count(LLMCall.id)).where(LLMCall.user_id == user.id)
    )
    assert remaining == 0


# --- CLI llm-check test ---
def test_cli_llm_check(
    db_session_4a: Session, llm_user: User, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_provider = FakeLLMProvider(
        health=ProviderHealth(
            healthy=True, status="ok", message="All systems operational", latency_ms=42
        )
    )

    with (
        patch("jobagent.cli.get_db_session") as mock_get_sess,
        patch("jobagent.llm.interface.get_provider", return_value=fake_provider),
    ):
        mock_get_sess.return_value.__enter__.return_value = db_session_4a
        mock_get_sess.return_value.__exit__.return_value = False

        args = MagicMock()
        args.user_id = str(llm_user.id)
        args.fallback = False
        handle_llm_check(args)

    captured = capsys.readouterr()
    assert "Running LLM health check" in captured.out
    assert "Status:   ok" in captured.out
    assert "Latency:  42 ms" in captured.out
    assert "All systems operational" in captured.out
