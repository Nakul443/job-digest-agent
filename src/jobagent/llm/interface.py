"""Single doorway for LLM execution, task dispatch, validation, and call logging."""

import time
import uuid
from dataclasses import dataclass
from typing import Any, TypeVar

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from jobagent.db.models import LLMCall, Run, User
from jobagent.llm.exceptions import (
    DailyCapReachedError,
    InvalidOutputError,
    LLMError,
    ModelNotFoundError,
    ProviderUnreachableError,
    RateLimitError,
)
from jobagent.llm.keys import load_gemini_api_key
from jobagent.llm.providers.base import BaseLLMProvider, ProviderHealth
from jobagent.llm.providers.gemini_provider import GeminiProvider
from jobagent.llm.providers.ollama_provider import OllamaProvider
from jobagent.llm.tasks.draft_answer import (
    DraftAnswerInput,
    DraftAnswerOutput,
    build_draft_answer_prompt,
    check_draft_answer_content,
)
from jobagent.llm.tasks.map_fields import (
    MapFieldsInput,
    MapFieldsOutput,
    MapFieldsValidatedResult,
    build_map_fields_prompt,
    check_map_fields_content,
)
from jobagent.llm.tasks.parse_resume import (
    ParseResumeInput,
    ParseResumeOutput,
    ParseResumeResult,
    build_parse_resume_prompt,
    check_parse_resume_content,
)
from jobagent.llm.tasks.score_job import (
    ScoreJobInput,
    ScoreJobOutput,
    build_score_job_prompt,
    check_score_job_content,
)

T = TypeVar("T")

# Provider registry
_PROVIDER_REGISTRY: dict[str, type[BaseLLMProvider]] = {
    "ollama": OllamaProvider,
    "gemini": GeminiProvider,
}

SUPPORTED_PROVIDERS = {"ollama", "gemini"}


def register_provider(name: str, provider_cls: type[BaseLLMProvider]) -> None:
    """Register or override a provider class in the provider registry."""
    _PROVIDER_REGISTRY[name] = provider_cls


def get_provider(
    provider_name: str,
    session: Session | None = None,
    user_id: uuid.UUID | None = None,
) -> BaseLLMProvider:
    """Instantiate and return the requested LLM provider."""
    cls = _PROVIDER_REGISTRY.get(provider_name.lower())
    if not cls:
        raise ValueError(f"Unsupported LLM provider: '{provider_name}'")

    if provider_name.lower() == "gemini":
        api_key = None
        if session is not None and user_id is not None:
            api_key = load_gemini_api_key(session, user_id)
        return cls(api_key=api_key)

    return cls()


@dataclass
class LLMResult[T]:
    """Result returned to caller with provider metadata."""

    data: T
    provider: str
    model: str
    latency_ms: int | None = None


def _log_llm_call(
    session: Session,
    user_id: uuid.UUID,
    run_id: uuid.UUID | None,
    task: str,
    provider: str,
    model: str,
    status: str,
    attempt: int,
    latency_ms: int | None,
) -> LLMCall:
    """Record LLM call metadata into the database (no content or secrets)."""
    call_record = LLMCall(
        user_id=user_id,
        run_id=run_id,
        task=task,
        provider=provider,
        model=model,
        status=status,
        attempt=attempt,
        latency_ms=latency_ms,
    )
    session.add(call_record)
    session.commit()
    return call_record


def health_check(
    user: User,
    session: Session,
    provider_override: BaseLLMProvider | None = None,
    check_fallback: bool = False,
) -> ProviderHealth:
    """Check health of user's configured LLM provider and model."""
    if check_fallback:
        provider_name = (
            user.settings.fallback_llm_provider
            if user.settings and user.settings.fallback_llm_provider
            else "ollama"
        )
        model_name = (
            user.settings.fallback_llm_model
            if user.settings and user.settings.fallback_llm_model
            else "qwen2.5:7b"
        )
    else:
        provider_name = (
            user.settings.llm_provider
            if user.settings and user.settings.llm_provider
            else "ollama"
        )
        model_name = (
            user.settings.llm_model
            if user.settings and user.settings.llm_model
            else "qwen2.5:7b"
        )

    provider = provider_override or get_provider(
        provider_name, session=session, user_id=user.id
    )
    health = provider.health_check(model=model_name)

    # Log health check call
    status_str = "ok" if health.healthy else health.status
    _log_llm_call(
        session=session,
        user_id=user.id,
        run_id=None,
        task="health_check",
        provider=provider.provider_name,
        model=model_name,
        status=status_str,
        attempt=1,
        latency_ms=health.latency_ms,
    )

    return health


def _execute_provider_attempts(
    provider: BaseLLMProvider,
    model_name: str,
    task: str,
    prompt: str,
    output_schema: type[BaseModel],
    validate_fn: Any,
    user: User,
    session: Session,
    run: Run | None,
) -> tuple[Any, int]:
    """Execute task on a specific provider, managing invalid_output and rate_limit retries."""
    max_attempts = 2
    attempt = 1
    while attempt <= max_attempts:
        start_time = time.perf_counter()
        try:
            raw_result = provider.generate_structured(
                prompt=prompt,
                output_schema=output_schema,
                model=model_name,
                temperature=0.0,
            )
            validated = validate_fn(raw_result)
            latency_ms = int((time.perf_counter() - start_time) * 1000)

            _log_llm_call(
                session=session,
                user_id=user.id,
                run_id=run.id if run else None,
                task=task,
                provider=provider.provider_name,
                model=model_name,
                status="ok",
                attempt=attempt,
                latency_ms=latency_ms,
            )
            return validated, latency_ms

        except InvalidOutputError as err:
            latency_ms = int((time.perf_counter() - start_time) * 1000)
            _log_llm_call(
                session=session,
                user_id=user.id,
                run_id=run.id if run else None,
                task=task,
                provider=provider.provider_name,
                model=model_name,
                status="invalid_output",
                attempt=attempt,
                latency_ms=latency_ms,
            )
            if attempt >= max_attempts:
                raise InvalidOutputError(
                    f"LLM task '{task}' failed with invalid output after retry: {err}"
                ) from err
            attempt += 1

        except RateLimitError as err:
            latency_ms = int((time.perf_counter() - start_time) * 1000)
            _log_llm_call(
                session=session,
                user_id=user.id,
                run_id=run.id if run else None,
                task=task,
                provider=provider.provider_name,
                model=model_name,
                status="rate_limited",
                attempt=attempt,
                latency_ms=latency_ms,
            )
            if attempt >= max_attempts:
                raise
            # Wait and retry once on rate limit
            wait_time = max(provider.pacing_seconds, 1.0)
            time.sleep(wait_time)
            attempt += 1

        except ProviderUnreachableError as err:
            latency_ms = int((time.perf_counter() - start_time) * 1000)
            _log_llm_call(
                session=session,
                user_id=user.id,
                run_id=run.id if run else None,
                task=task,
                provider=provider.provider_name,
                model=model_name,
                status="error",
                attempt=attempt,
                latency_ms=latency_ms,
            )
            raise

        except Exception as err:
            latency_ms = int((time.perf_counter() - start_time) * 1000)
            _log_llm_call(
                session=session,
                user_id=user.id,
                run_id=run.id if run else None,
                task=task,
                provider=provider.provider_name,
                model=model_name,
                status="error",
                attempt=attempt,
                latency_ms=latency_ms,
            )
            raise LLMError(f"Unexpected error running task '{task}': {err}") from err

    raise InvalidOutputError(f"LLM task '{task}' failed validation.")


def run_task(
    task: str,
    input_data: Any,
    user: User,
    session: Session,
    run: Run | None = None,
    provider_override: BaseLLMProvider | None = None,
) -> LLMResult[Any]:
    """Execute an LLM task with validation, retries, rate/cap checks, and fallback provider."""
    primary_provider_name = (
        user.settings.llm_provider
        if user.settings and user.settings.llm_provider
        else "ollama"
    )
    primary_model_name = (
        user.settings.llm_model
        if user.settings and user.settings.llm_model
        else "qwen2.5:7b"
    )
    daily_cap = (
        user.settings.daily_llm_call_cap
        if user.settings and user.settings.daily_llm_call_cap is not None
        else 150
    )

    # 1. Cap enforcement: only for score_job with an active run
    if task == "score_job" and run is not None:
        stmt = (
            select(func.count(LLMCall.id))
            .where(LLMCall.user_id == user.id)
            .where(LLMCall.run_id == run.id)
            .where(LLMCall.task == "score_job")
        )
        calls_count = session.scalar(stmt) or 0
        if calls_count >= daily_cap:
            raise DailyCapReachedError(
                f"Daily LLM call cap ({daily_cap}) reached for run {run.id}."
            )

    # 2. Task setup: schemas and prompts
    if task == "score_job":
        if not isinstance(input_data, ScoreJobInput):
            raise ValueError("Expected ScoreJobInput for score_job task")
        prompt = build_score_job_prompt(input_data)
        output_schema = ScoreJobOutput

        def validate_fn(raw_out: Any) -> Any:
            return check_score_job_content(raw_out, input_data)

    elif task == "parse_resume":
        if not isinstance(input_data, ParseResumeInput):
            raise ValueError("Expected ParseResumeInput for parse_resume task")
        prompt = build_parse_resume_prompt(input_data)
        output_schema = ParseResumeOutput

        def validate_fn(raw_out: Any) -> Any:
            return check_parse_resume_content(raw_out, input_data)

    elif task == "map_fields":
        if not isinstance(input_data, MapFieldsInput):
            raise ValueError("Expected MapFieldsInput for map_fields task")
        prompt = build_map_fields_prompt(input_data)
        output_schema = MapFieldsOutput

        def validate_fn(raw_out: Any) -> Any:
            return check_map_fields_content(raw_out, input_data)

    elif task == "draft_answer":
        if not isinstance(input_data, DraftAnswerInput):
            raise ValueError("Expected DraftAnswerInput for draft_answer task")
        prompt = build_draft_answer_prompt(input_data)
        output_schema = DraftAnswerOutput

        def validate_fn(raw_out: Any) -> Any:
            return check_draft_answer_content(raw_out, input_data)

    else:
        raise ValueError(f"Unknown task: '{task}'")

    # 3. Primary provider execution
    primary_provider = provider_override or get_provider(
        primary_provider_name, session=session, user_id=user.id
    )

    try:
        validated, latency_ms = _execute_provider_attempts(
            provider=primary_provider,
            model_name=primary_model_name,
            task=task,
            prompt=prompt,
            output_schema=output_schema,
            validate_fn=validate_fn,
            user=user,
            session=session,
            run=run,
        )
        return LLMResult(
            data=validated,
            provider=primary_provider.provider_name,
            model=primary_model_name,
            latency_ms=latency_ms,
        )
    except (ProviderUnreachableError, RateLimitError) as primary_err:
        fallback_name = user.settings.fallback_llm_provider if user.settings else None
        fallback_model = user.settings.fallback_llm_model if user.settings else None
        # Use fallback only if configured and no provider_override was supplied
        if not fallback_name or provider_override is not None:
            raise primary_err

        fallback_provider = get_provider(
            fallback_name, session=session, user_id=user.id
        )
        validated, latency_ms = _execute_provider_attempts(
            provider=fallback_provider,
            model_name=fallback_model or "default",
            task=task,
            prompt=prompt,
            output_schema=output_schema,
            validate_fn=validate_fn,
            user=user,
            session=session,
            run=run,
        )
        return LLMResult(
            data=validated,
            provider=fallback_provider.provider_name,
            model=fallback_model or "default",
            latency_ms=latency_ms,
        )
