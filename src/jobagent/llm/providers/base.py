"""Provider interface contract for LLM backends."""

from abc import ABC, abstractmethod
from typing import TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


class ProviderHealth(BaseModel):
    """Health check outcome."""

    healthy: bool
    status: str  # "ok", "unreachable", "model_not_found", "error", "rate_limited"
    message: str
    latency_ms: int | None = None


class BaseLLMProvider(ABC):
    """Abstract base class for all LLM providers."""

    provider_name: str
    pacing_seconds: float = 0.0

    @abstractmethod
    def generate_structured(
        self,
        prompt: str,
        output_schema: type[T],
        model: str,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        timeout: float = 60.0,
    ) -> T:
        """Generate structured output adhering to the given Pydantic schema."""

    @abstractmethod
    def health_check(self, model: str, timeout: float = 10.0) -> ProviderHealth:
        """Check if provider is reachable and specified model is available."""
