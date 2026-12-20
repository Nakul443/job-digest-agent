"""Gemini provider adapter using official google-genai SDK."""

import json
import time
from typing import TypeVar

from google import genai
from google.genai import errors, types
from pydantic import BaseModel, ValidationError

from jobagent.config import get_settings
from jobagent.llm.exceptions import (
    InvalidOutputError,
    ModelNotFoundError,
    ProviderUnreachableError,
    RateLimitError,
)
from jobagent.llm.providers.base import BaseLLMProvider, ProviderHealth

T = TypeVar("T", bound=BaseModel)


class GeminiProvider(BaseLLMProvider):
    """Adapter for Google Gemini models via google-genai SDK."""

    provider_name: str = "gemini"

    def __init__(
        self,
        api_key: str | None = None,
        pacing_seconds: float | None = None,
    ) -> None:
        self.api_key = api_key
        if pacing_seconds is not None:
            self.pacing_seconds = pacing_seconds
        else:
            try:
                self.pacing_seconds = get_settings().GEMINI_PACING_SECONDS
            except Exception:
                self.pacing_seconds = 4.5
        self._last_call_time: float = 0.0

    def _pace(self) -> None:
        """Enforce minimum wait between consecutive calls to satisfy rate limits."""
        if self.pacing_seconds > 0 and self._last_call_time > 0:
            elapsed = time.monotonic() - self._last_call_time
            if elapsed < self.pacing_seconds:
                time.sleep(self.pacing_seconds - elapsed)
        self._last_call_time = time.monotonic()

    def generate_structured(
        self,
        prompt: str,
        output_schema: type[T],
        model: str,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        timeout: float = 60.0,
    ) -> T:
        """Call Gemini API with structured JSON schema output and validate result."""
        if not self.api_key:
            raise ProviderUnreachableError(
                "Gemini API key is not configured. Use 'set-llm-key' to store it."
            )

        self._pace()

        try:
            client = genai.Client(api_key=self.api_key)
            config = types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=output_schema,
                temperature=temperature,
            )
            if max_tokens is not None:
                config.max_output_tokens = max_tokens

            response = client.models.generate_content(
                model=model,
                contents=prompt,
                config=config,
            )
            content = response.text
            if not content or not content.strip():
                raise InvalidOutputError("Gemini returned an empty response")

            return output_schema.model_validate_json(content)

        except errors.APIError as err:
            err_str = str(err).lower()
            code = getattr(err, "code", None)
            status = getattr(err, "status", "")

            if (
                code == 429
                or status == "RESOURCE_EXHAUSTED"
                or "resource_exhausted" in err_str
                or "rate limit" in err_str
                or "quota" in err_str
            ):
                raise RateLimitError(
                    f"Gemini rate limit reported ({code} {status}): {err}"
                ) from err

            if code == 404 or status == "NOT_FOUND" or "not_found" in err_str:
                raise ModelNotFoundError(
                    f"Gemini model '{model}' not found: {err}"
                ) from err

            if (
                code in (401, 403)
                or "permission_denied" in err_str
                or "unauthenticated" in err_str
            ):
                raise ProviderUnreachableError(
                    f"Gemini authentication or permission error ({code}): {err}"
                ) from err

            raise ProviderUnreachableError(
                f"Gemini API error ({code} {status}): {err}"
            ) from err

        except (ValidationError, json.JSONDecodeError, ValueError) as err:
            raise InvalidOutputError(
                f"Failed to validate output schema: {err}"
            ) from err

        except Exception as err:
            err_name = type(err).__name__
            if "Timeout" in err_name:
                raise ProviderUnreachableError(
                    f"Gemini request timed out after {timeout}s: {err}"
                ) from err
            if "Connect" in err_name:
                raise ProviderUnreachableError(
                    f"Could not connect to Gemini service: {err}"
                ) from err
            raise

    def health_check(self, model: str, timeout: float = 10.0) -> ProviderHealth:
        """Check if Gemini service is reachable, key is valid, and model is available."""
        if not self.api_key:
            return ProviderHealth(
                healthy=False,
                status="unreachable",
                message="Gemini API key is not configured. Store your key using 'set-llm-key'.",
            )

        start_t = time.perf_counter()
        try:
            client = genai.Client(api_key=self.api_key)
            client.models.get(model=model)
            latency_ms = int((time.perf_counter() - start_t) * 1000)
            return ProviderHealth(
                healthy=True,
                status="ok",
                message=f"Gemini is reachable and model '{model}' is ready.",
                latency_ms=latency_ms,
            )
        except errors.APIError as err:
            latency_ms = int((time.perf_counter() - start_t) * 1000)
            err_str = str(err).lower()
            code = getattr(err, "code", None)
            status = getattr(err, "status", "")

            if code == 404 or status == "NOT_FOUND" or "not_found" in err_str:
                return ProviderHealth(
                    healthy=False,
                    status="model_not_found",
                    message=f"Model '{model}' not found in Gemini: {err}",
                    latency_ms=latency_ms,
                )
            if (
                code == 429
                or status == "RESOURCE_EXHAUSTED"
                or "resource_exhausted" in err_str
                or "rate limit" in err_str
            ):
                return ProviderHealth(
                    healthy=False,
                    status="rate_limited",
                    message=f"Gemini rate limit reached: {err}",
                    latency_ms=latency_ms,
                )
            if code in (401, 403) or "unauthenticated" in err_str:
                return ProviderHealth(
                    healthy=False,
                    status="unreachable",
                    message=f"Gemini authentication failed (check API key): {err}",
                    latency_ms=latency_ms,
                )
            return ProviderHealth(
                healthy=False,
                status="error",
                message=f"Gemini health check error ({code}): {err}",
                latency_ms=latency_ms,
            )
        except Exception as err:
            latency_ms = int((time.perf_counter() - start_t) * 1000)
            return ProviderHealth(
                healthy=False,
                status="unreachable",
                message=f"Gemini connection error: {err}",
                latency_ms=latency_ms,
            )
