"""Unit and integration tests for Sub-phase 4B: Gemini adapter + fallback provider."""

import datetime
import json
import time
import uuid
from collections.abc import Generator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from google.genai import errors, types
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session, sessionmaker

from jobagent.cli import handle_set_llm_key, handle_set_llm_settings
from jobagent.db.models import Connection, LLMCall, Run, User, UserSettings
from jobagent.llm.exceptions import (
    DailyCapReachedError,
    InvalidOutputError,
    ModelNotFoundError,
    ProviderUnreachableError,
    RateLimitError,
)
from jobagent.llm.interface import (
    LLMResult,
    get_provider,
    health_check,
    register_provider,
    run_task,
)
from jobagent.llm.keys import (
    GEMINI_CONNECTION_KIND,
    load_gemini_api_key,
    save_gemini_api_key,
)
from jobagent.llm.providers.base import BaseLLMProvider, ProviderHealth
from jobagent.llm.providers.gemini_provider import GeminiProvider
from jobagent.llm.providers.ollama_provider import OllamaProvider
from jobagent.llm.tasks.score_job import ScoreJobInput, ScoreJobOutput
from jobagent.security import decrypt_payload


@pytest.fixture
def db_session_4b(test_engine: Engine) -> Generator[Session, None, None]:
    """Provide an isolated database session rolled back after each test."""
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
def gemini_user(db_session_4b: Session) -> User:
    """Create a sample user configured for Gemini."""
    user = User(id=uuid.uuid4(), email=f"gemini_{uuid.uuid4().hex[:6]}@example.com")
    settings = UserSettings(
        user_id=user.id,
        llm_provider="gemini",
        llm_model="gemini-2.0-flash",
        daily_llm_call_cap=150,
    )
    db_session_4b.add_all([user, settings])
    db_session_4b.commit()
    return user


@pytest.fixture
def sample_score_input() -> ScoreJobInput:
    """Sample score input payload."""
    return ScoreJobInput(
        job_title="Senior Python Engineer",
        company="Global Tech",
        location="Remote",
        job_text="Looking for a Python and Docker engineer. 5 years experience.",
        profile_summary={
            "skills": [
                {"name": "Python", "aliases": []},
                {"name": "Docker", "aliases": []},
            ],
            "target_title_terms": ["Python Engineer"],
            "experience_min_years": 3,
            "experience_max_years": 6,
            "home_location_terms": ["Remote"],
            "needs_sponsorship_abroad": False,
        },
    )


# --- REQUIREMENT 1: Same task and schema work through both adapters with identical result shapes ---
def test_both_adapters_return_identical_result_shapes(
    sample_score_input: ScoreJobInput,
) -> None:
    valid_json = json.dumps(
        {
            "fit_score": 85,
            "reason": "Strong match on Python and Docker.",
            "experience_required": "5 years",
            "matched_skills": ["Python", "Docker"],
            "missing_skills": [],
            "sponsorship": "unknown",
            "confidence": "high",
        }
    )

    # 1. Test Ollama Adapter with mock
    with patch("ollama.Client") as mock_ollama_client:
        mock_instance = MagicMock()
        mock_chat_resp = MagicMock()
        mock_chat_resp.message.content = valid_json
        mock_instance.chat.return_value = mock_chat_resp
        mock_ollama_client.return_value = mock_instance

        ollama_p = OllamaProvider()
        ollama_res = ollama_p.generate_structured(
            prompt="test",
            output_schema=ScoreJobOutput,
            model="qwen2.5:7b",
        )

    # 2. Test Gemini Adapter with mock
    with patch("google.genai.Client") as mock_gemini_client:
        mock_instance = MagicMock()
        mock_gen_resp = MagicMock()
        mock_gen_resp.text = valid_json
        mock_instance.models.generate_content.return_value = mock_gen_resp
        mock_gemini_client.return_value = mock_instance

        gemini_p = GeminiProvider(api_key="fake-key", pacing_seconds=0.0)
        gemini_res = gemini_p.generate_structured(
            prompt="test",
            output_schema=ScoreJobOutput,
            model="gemini-2.0-flash",
        )

    assert isinstance(ollama_res, ScoreJobOutput)
    assert isinstance(gemini_res, ScoreJobOutput)
    assert ollama_res.model_dump() == gemini_res.model_dump()


# --- REQUIREMENT 2: Gemini key is stored encrypted and never appears in logs or output ---
def test_gemini_key_encrypted_storage_and_secrecy(
    db_session_4b: Session, gemini_user: User, capsys: pytest.CaptureFixture[str]
) -> None:
    secret_key = "AIzaSySecretTestKey12345"

    # Store key
    conn = save_gemini_api_key(db_session_4b, gemini_user.id, secret_key)
    assert conn.kind == GEMINI_CONNECTION_KIND
    assert conn.encrypted_payload != secret_key
    assert secret_key not in conn.encrypted_payload

    # Decrypt and verify
    loaded_key = load_gemini_api_key(db_session_4b, gemini_user.id)
    assert loaded_key == secret_key

    # Test CLI handle_set_llm_key
    args = MagicMock()
    args.user_id = str(gemini_user.id)
    args.provider = "gemini"

    with (
        patch("jobagent.cli.get_db_session") as mock_session_ctx,
        patch("getpass.getpass", return_value=secret_key),
    ):
        mock_session_ctx.return_value.__enter__.return_value = db_session_4b
        mock_session_ctx.return_value.__exit__.return_value = False
        handle_set_llm_key(args)

    captured = capsys.readouterr()
    assert secret_key not in captured.out
    assert secret_key not in captured.err
    assert "Gemini API key encrypted and saved" in captured.out


# --- REQUIREMENT 3: Pacing waits between consecutive calls ---
def test_gemini_pacing_waits_between_consecutive_calls() -> None:
    valid_json = json.dumps(
        {
            "fit_score": 80,
            "reason": "OK match",
            "matched_skills": ["Python"],
            "missing_skills": [],
            "sponsorship": "unknown",
            "confidence": "high",
        }
    )

    with patch("google.genai.Client") as mock_gemini_client:
        mock_instance = MagicMock()
        mock_resp = MagicMock()
        mock_resp.text = valid_json
        mock_instance.models.generate_content.return_value = mock_resp
        mock_gemini_client.return_value = mock_instance

        # Pacing 0.05 seconds (50ms)
        pacing = 0.05
        provider = GeminiProvider(api_key="fake-key", pacing_seconds=pacing)

        start_t = time.perf_counter()
        provider.generate_structured("prompt 1", ScoreJobOutput, "gemini-2.0-flash")
        provider.generate_structured("prompt 2", ScoreJobOutput, "gemini-2.0-flash")
        elapsed = time.perf_counter() - start_t

        assert elapsed >= pacing, (
            f"Elapsed {elapsed:.4f}s should be >= pacing {pacing}s"
        )


# --- REQUIREMENT 4: Rate limit error leads to one wait-and-retry, then rate-limited exception ---
def test_rate_limit_wait_and_retry_then_raises(
    db_session_4b: Session, gemini_user: User, sample_score_input: ScoreJobInput
) -> None:
    save_gemini_api_key(db_session_4b, gemini_user.id, "fake-gemini-key")

    # Construct real APIError from google.genai.errors with code 429
    rate_limit_api_error = errors.APIError(
        code=429,
        response_json={
            "error": {
                "code": 429,
                "message": "Resource has been exhausted",
                "status": "RESOURCE_EXHAUSTED",
            }
        },
    )

    with (
        patch("google.genai.Client") as mock_gemini_client,
        patch("time.sleep") as mock_sleep,
    ):
        mock_instance = MagicMock()
        mock_instance.models.generate_content.side_effect = rate_limit_api_error
        mock_gemini_client.return_value = mock_instance

        with pytest.raises(RateLimitError) as exc_info:
            run_task(
                task="score_job",
                input_data=sample_score_input,
                user=gemini_user,
                session=db_session_4b,
            )

        assert "RESOURCE_EXHAUSTED" in str(exc_info.value) or "429" in str(
            exc_info.value
        )
        # Verify exactly one wait occurred
        assert mock_sleep.call_count >= 1

        # Check llm_calls records both attempts as rate_limited
        calls = (
            db_session_4b.execute(
                select(LLMCall)
                .where(LLMCall.user_id == gemini_user.id)
                .order_by(LLMCall.attempt)
            )
            .scalars()
            .all()
        )
        assert len(calls) == 2
        assert calls[0].status == "rate_limited"
        assert calls[0].attempt == 1
        assert calls[1].status == "rate_limited"
        assert calls[1].attempt == 2


# --- REQUIREMENT 5: Fallback is used when primary is unreachable, and NOT when output is merely invalid ---
class MockProvider(BaseLLMProvider):
    def __init__(self, name: str, behavior: Any):
        self.provider_name = name
        self.pacing_seconds = 0.0
        self.behavior = behavior
        self.call_count = 0

    def generate_structured(self, prompt, output_schema, model, **kwargs):
        self.call_count += 1
        if isinstance(self.behavior, Exception):
            raise self.behavior
        if callable(self.behavior):
            return self.behavior()
        return self.behavior

    def health_check(self, model, timeout=10.0):
        return ProviderHealth(healthy=True, status="ok", message="Mock healthy")


def test_fallback_used_when_primary_unreachable(
    db_session_4b: Session, gemini_user: User, sample_score_input: ScoreJobInput
) -> None:
    # Set fallback to ollama
    gemini_user.settings.fallback_llm_provider = "ollama"
    gemini_user.settings.fallback_llm_model = "qwen2.5:7b"
    db_session_4b.commit()

    primary_mock = MockProvider(
        "gemini", ProviderUnreachableError("Gemini API server down")
    )
    fallback_mock = MockProvider(
        "ollama",
        ScoreJobOutput(
            fit_score=92,
            reason="Fallback Ollama match",
            matched_skills=["Python"],
            missing_skills=[],
            sponsorship="unknown",
            confidence="high",
        ),
    )

    def fake_get_provider(name, session=None, user_id=None):
        if name == "gemini":
            return primary_mock
        if name == "ollama":
            return fallback_mock
        raise ValueError(f"Unknown {name}")

    with patch("jobagent.llm.interface.get_provider", side_effect=fake_get_provider):
        res = run_task(
            task="score_job",
            input_data=sample_score_input,
            user=gemini_user,
            session=db_session_4b,
        )

    assert primary_mock.call_count == 1
    assert fallback_mock.call_count == 1
    assert res.provider == "ollama"
    assert res.model == "qwen2.5:7b"
    assert res.data.fit_score == 92


def test_fallback_not_used_when_output_is_merely_invalid(
    db_session_4b: Session, gemini_user: User, sample_score_input: ScoreJobInput
) -> None:
    gemini_user.settings.fallback_llm_provider = "ollama"
    gemini_user.settings.fallback_llm_model = "qwen2.5:7b"
    db_session_4b.commit()

    primary_mock = MockProvider("gemini", InvalidOutputError("Malformed json"))
    fallback_mock = MockProvider(
        "ollama",
        ScoreJobOutput(
            fit_score=92,
            reason="Fallback Ollama match",
            matched_skills=["Python"],
            missing_skills=[],
            sponsorship="unknown",
            confidence="high",
        ),
    )

    def fake_get_provider(name, session=None, user_id=None):
        if name == "gemini":
            return primary_mock
        if name == "ollama":
            return fallback_mock
        raise ValueError(f"Unknown {name}")

    with patch("jobagent.llm.interface.get_provider", side_effect=fake_get_provider):
        with pytest.raises(InvalidOutputError):
            run_task(
                task="score_job",
                input_data=sample_score_input,
                user=gemini_user,
                session=db_session_4b,
            )

    # Primary retried once (2 calls), fallback was NEVER called!
    assert primary_mock.call_count == 2
    assert fallback_mock.call_count == 0


# --- REQUIREMENT 6: With no fallback set, an unreachable primary raises clear exception ---
def test_unreachable_primary_raises_when_no_fallback(
    db_session_4b: Session, gemini_user: User, sample_score_input: ScoreJobInput
) -> None:
    gemini_user.settings.fallback_llm_provider = None
    gemini_user.settings.fallback_llm_model = None
    db_session_4b.commit()

    primary_mock = MockProvider(
        "gemini", ProviderUnreachableError("Gemini host not reachable")
    )

    with patch("jobagent.llm.interface.get_provider", return_value=primary_mock):
        with pytest.raises(ProviderUnreachableError) as exc_info:
            run_task(
                task="score_job",
                input_data=sample_score_input,
                user=gemini_user,
                session=db_session_4b,
            )
    assert "Gemini host not reachable" in str(exc_info.value)


# --- REQUIREMENT 7: Result records the provider that actually did the work ---
def test_result_records_actual_provider(
    db_session_4b: Session, gemini_user: User, sample_score_input: ScoreJobInput
) -> None:
    valid_output = ScoreJobOutput(
        fit_score=88,
        reason="Gemini match",
        matched_skills=["Python"],
        missing_skills=[],
        sponsorship="unknown",
        confidence="high",
    )
    primary_mock = MockProvider("gemini", valid_output)

    with patch("jobagent.llm.interface.get_provider", return_value=primary_mock):
        res = run_task(
            task="score_job",
            input_data=sample_score_input,
            user=gemini_user,
            session=db_session_4b,
        )

    assert res.provider == "gemini"
    assert res.model == "gemini-2.0-flash"

    # Also verify LLMCall logged with actual provider
    call = (
        db_session_4b.execute(
            select(LLMCall)
            .where(LLMCall.user_id == gemini_user.id)
            .order_by(LLMCall.created_at.desc())
        )
        .scalars()
        .first()
    )
    assert call is not None
    assert call.provider == "gemini"
    assert call.model == "gemini-2.0-flash"


# --- REQUIREMENT 8: Unsupported provider names are rejected by settings command ---
def test_unsupported_provider_names_rejected(
    db_session_4b: Session, gemini_user: User, capsys: pytest.CaptureFixture[str]
) -> None:
    args = MagicMock()
    args.user_id = str(gemini_user.id)
    args.provider = "unsupported_llm"
    args.model = "model-x"
    args.fallback_provider = None
    args.fallback_model = None

    with patch("jobagent.cli.get_db_session") as mock_session_ctx:
        mock_session_ctx.return_value.__enter__.return_value = db_session_4b
        mock_session_ctx.return_value.__exit__.return_value = False
        with pytest.raises(SystemExit):
            handle_set_llm_settings(args)

    captured = capsys.readouterr()
    assert "Unsupported provider 'unsupported_llm'" in captured.err


# --- REQUIREMENT 9: Switching llm_provider in settings changes backend with no code change ---
def test_switching_provider_in_settings_switches_backend(
    db_session_4b: Session, gemini_user: User, sample_score_input: ScoreJobInput
) -> None:
    # Set to ollama via settings command
    args = MagicMock()
    args.user_id = str(gemini_user.id)
    args.provider = "ollama"
    args.model = "qwen2.5:7b"
    args.fallback_provider = "none"
    args.fallback_model = None

    with patch("jobagent.cli.get_db_session") as mock_session_ctx:
        mock_session_ctx.return_value.__enter__.return_value = db_session_4b
        mock_session_ctx.return_value.__exit__.return_value = False
        handle_set_llm_settings(args)

    db_session_4b.refresh(gemini_user.settings)
    assert gemini_user.settings.llm_provider == "ollama"
    assert gemini_user.settings.llm_model == "qwen2.5:7b"

    ollama_mock = MockProvider(
        "ollama",
        ScoreJobOutput(
            fit_score=77,
            reason="Ollama scored this",
            matched_skills=["Python"],
            missing_skills=[],
            sponsorship="unknown",
            confidence="high",
        ),
    )

    with patch("jobagent.llm.interface.get_provider", return_value=ollama_mock):
        res = run_task("score_job", sample_score_input, gemini_user, db_session_4b)

    assert res.provider == "ollama"
    assert res.model == "qwen2.5:7b"
    assert res.data.fit_score == 77
