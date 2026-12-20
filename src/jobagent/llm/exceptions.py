"""Exceptions for the LLM subsystem."""


class LLMError(Exception):
    """Base exception for all LLM errors."""


class ProviderUnreachableError(LLMError):
    """Raised when the LLM provider host or service cannot be reached."""


class ModelNotFoundError(ProviderUnreachableError):
    """Raised when the specified model is not available or pulled locally."""


class RateLimitError(LLMError):
    """Raised when the provider reports a rate limit."""


class DailyCapReachedError(LLMError):
    """Raised when the daily LLM call cap has been reached for a run."""


class InvalidOutputError(LLMError):
    """Raised when the LLM output is not valid JSON, breaks schema, or fails content checks."""
