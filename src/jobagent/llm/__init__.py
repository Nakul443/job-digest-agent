"""LLM module doorway."""

from jobagent.llm.exceptions import (
    DailyCapReachedError,
    InvalidOutputError,
    LLMError,
    ModelNotFoundError,
    ProviderUnreachableError,
    RateLimitError,
)
from jobagent.llm.interface import (
    SUPPORTED_PROVIDERS,
    LLMResult,
    get_provider,
    health_check,
    register_provider,
    run_task,
)
from jobagent.llm.keys import load_gemini_api_key, save_gemini_api_key

__all__ = [
    "LLMError",
    "ProviderUnreachableError",
    "ModelNotFoundError",
    "RateLimitError",
    "DailyCapReachedError",
    "InvalidOutputError",
    "SUPPORTED_PROVIDERS",
    "LLMResult",
    "get_provider",
    "register_provider",
    "run_task",
    "health_check",
    "save_gemini_api_key",
    "load_gemini_api_key",
]
