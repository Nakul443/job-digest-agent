"""Ollama provider adapter."""

import json
import time
from typing import TypeVar

import ollama
from pydantic import BaseModel, ValidationError

from jobagent.config import get_settings
from jobagent.llm.exceptions import (
    InvalidOutputError,
    ModelNotFoundError,
    ProviderUnreachableError,
)
from jobagent.llm.providers.base import BaseLLMProvider, ProviderHealth

T = TypeVar("T", bound=BaseModel)


class OllamaProvider(BaseLLMProvider):
    """Adapter for local Ollama instances."""

    provider_name: str = "ollama"
    pacing_seconds: float = 0.0

    def __init__(self, host: str | None = None) -> None:
        try:
            settings_host = get_settings().OLLAMA_HOST
        except Exception:
            settings_host = None
        self.host = host or settings_host

    def generate_structured(
        self,
        prompt: str,
        output_schema: type[T],
        model: str,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        timeout: float = 60.0,
    ) -> T:
        """Call Ollama chat API with JSON schema constraint and parse structured output."""
        try:
            client = ollama.Client(host=self.host, timeout=timeout)
            options: dict[str, object] = {"temperature": temperature}
            if max_tokens is not None:
                options["num_predict"] = max_tokens

            response = client.chat(
                model=model,
                messages=[{"role": "user", "content": prompt}],
                format=output_schema.model_json_schema(),
                options=options,
            )
            content = response.message.content
            if not content or not content.strip():
                raise InvalidOutputError("Ollama returned an empty response")

            return output_schema.model_validate_json(content)
        except ConnectionError as err:
            raise ProviderUnreachableError(
                f"Could not connect to Ollama at {self.host or 'http://127.0.0.1:11434'}: {err}"
            ) from err
        except ollama.ResponseError as err:
            if getattr(err, "status_code", None) == 404:
                raise ModelNotFoundError(
                    f"Ollama model '{model}' not found: {err.error}"
                ) from err
            raise ProviderUnreachableError(
                f"Ollama response error ({getattr(err, 'status_code', 'unknown')}): {err.error}"
            ) from err
        except (ValidationError, json.JSONDecodeError, ValueError) as err:
            raise InvalidOutputError(
                f"Failed to validate output schema: {err}"
            ) from err
        except Exception as err:
            err_name = type(err).__name__
            if "Timeout" in err_name:
                raise ProviderUnreachableError(
                    f"Ollama request timed out after {timeout}s: {err}"
                ) from err
            if "Connect" in err_name:
                raise ProviderUnreachableError(
                    f"Could not connect to Ollama: {err}"
                ) from err
            raise

    def health_check(self, model: str, timeout: float = 10.0) -> ProviderHealth:
        """Verify that Ollama server is running and the specified model is present."""
        start_t = time.perf_counter()
        try:
            client = ollama.Client(host=self.host, timeout=timeout)
            tags_resp = client.list()
            latency_ms = int((time.perf_counter() - start_t) * 1000)

            available_models: list[str] = []
            for m in getattr(tags_resp, "models", []):
                if getattr(m, "model", None):
                    available_models.append(m.model)
                if getattr(m, "name", None) and m.name not in available_models:
                    available_models.append(m.name)

            # Match model name either exactly, with tag, or prefix
            model_found = False
            for m_name in available_models:
                if (
                    m_name == model
                    or m_name.startswith(f"{model}:")
                    or (":" in model and m_name.split(":")[0] == model.split(":")[0])
                ):
                    model_found = True
                    break

            if not model_found:
                return ProviderHealth(
                    healthy=False,
                    status="model_not_found",
                    message=(
                        f"Model '{model}' not found in Ollama. "
                        f"Available: {available_models}. Run: ollama pull {model}"
                    ),
                    latency_ms=latency_ms,
                )

            return ProviderHealth(
                healthy=True,
                status="ok",
                message=f"Ollama is reachable and model '{model}' is ready.",
                latency_ms=latency_ms,
            )
        except ConnectionError as err:
            latency_ms = int((time.perf_counter() - start_t) * 1000)
            return ProviderHealth(
                healthy=False,
                status="unreachable",
                message=f"Ollama not running or unreachable at {self.host or 'http://127.0.0.1:11434'}: {err}",
                latency_ms=latency_ms,
            )
        except Exception as err:
            latency_ms = int((time.perf_counter() - start_t) * 1000)
            err_name = type(err).__name__
            if "Connect" in err_name or "Timeout" in err_name:
                return ProviderHealth(
                    healthy=False,
                    status="unreachable",
                    message=f"Ollama connection error: {err}",
                    latency_ms=latency_ms,
                )
            return ProviderHealth(
                healthy=False,
                status="error",
                message=f"Ollama health check error: {err}",
                latency_ms=latency_ms,
            )
