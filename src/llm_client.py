"""Manage OpenRouter configuration, multimodal requests, and usage metadata."""

from base64 import b64encode
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from time import perf_counter, sleep
from typing import Generic, TypeVar

import httpx
from dotenv import dotenv_values
from pydantic import BaseModel, ValidationError

from .schemas import Slide

_ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
_RETRYABLE = {408, 429, 500, 502, 503, 504}
_Schema = TypeVar("_Schema", bound=BaseModel)
_Content = TypeVar("_Content")
_REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")


@dataclass(frozen=True, slots=True)
class RequestMetrics:
    model_id: str
    input_tokens: int | None
    output_tokens: int | None
    cost: float | None
    duration_seconds: float
    provider: str | None = None
    finish_reason: str | None = None
    native_finish_reason: str | None = None
    reasoning_tokens: int | None = None
    exception_type: str | None = None


@dataclass(frozen=True, slots=True)
class Completion(Generic[_Content]):
    content: _Content
    metrics: RequestMetrics


class OpenRouterError(RuntimeError):
    def __init__(self, message: str, metrics: RequestMetrics | None = None):
        super().__init__(message)
        self.metrics = metrics


class OpenRouterClient:
    """An HTTP client reusable across calls. Close it with a with block."""

    def __init__(
        self,
        *,
        env_path: str | Path = ".env",
        timeout: float | httpx.Timeout = 30.0,
        max_retries: int = 2,
        transport: httpx.BaseTransport | None = None,
    ):
        if type(max_retries) is not int or not 0 <= max_retries <= 3:
            raise ValueError("max_retries must be an integer between 0 and 3.")
        try:
            settings = dotenv_values(env_path, interpolate=False)
        except (OSError, UnicodeError):
            raise OpenRouterError("Could not read OpenRouter settings from .env.") from None
        key = (settings.get("OPENROUTER_API_KEY") or "").strip()
        model = (settings.get("OPENROUTER_MODEL") or "").strip()
        if not key or not model:
            raise OpenRouterError("Set OPENROUTER_API_KEY and OPENROUTER_MODEL in .env.")
        if not key.isascii() or not key.isprintable() or any(char.isspace() for char in key):
            raise OpenRouterError("OPENROUTER_API_KEY contains invalid characters.")
        if key in model:
            raise OpenRouterError("OPENROUTER_MODEL must contain a model ID.")
        self.model_id = model
        self._key = key
        self._max_retries = max_retries
        self._http = httpx.Client(
            headers={"Authorization": f"Bearer {key}"},
            timeout=timeout,
            transport=transport,
            follow_redirects=False,
            trust_env=False,
        )

    def __enter__(self) -> "OpenRouterClient":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def complete(
        self, prompt: str, *, slides: Sequence[Slide] = (), max_tokens: int = 512,
        reasoning_effort: str | None = None,
    ) -> Completion[str]:
        return self._request(prompt, slides, max_tokens, reasoning_effort=reasoning_effort)

    def complete_structured(
        self,
        prompt: str,
        schema: type[_Schema],
        *,
        slides: Sequence[Slide] = (),
        max_tokens: int = 512,
        reasoning_effort: str | None = None,
    ) -> Completion[_Schema]:
        result = self._request(prompt, slides, max_tokens, schema, reasoning_effort=reasoning_effort)
        try:
            parsed = schema.model_validate_json(result.content, strict=True, extra="forbid")
        except ValidationError as error:
            raise OpenRouterError(
                "OpenRouter returned invalid JSON or JSON that does not match the schema.",
                replace(result.metrics, exception_type=type(error).__name__),
            ) from None
        return Completion(parsed, result.metrics)

    def _request(
        self,
        prompt: str,
        slides: Sequence[Slide],
        max_tokens: int,
        schema: type[BaseModel] | None = None,
        *,
        reasoning_effort: str | None = None,
    ) -> Completion[str]:
        if type(max_tokens) is not int or max_tokens < 1:
            raise ValueError("max_tokens must be a positive integer.")
        content = prompt
        if slides:
            content = [{"type": "text", "text": prompt}]
            for slide in slides:
                content.extend([
                    {"type": "text", "text": f"Slide {slide.slide_number}\nEmbedded text:\n{slide.embedded_text}"},
                    {"type": "image_url", "image_url": {
                        "url": "data:image/png;base64," + b64encode(slide.png_bytes).decode("ascii")
                    }},
                ])
        payload = {
            "model": self.model_id,
            "messages": [{"role": "user", "content": content}],
            "max_tokens": max_tokens,
        }
        if reasoning_effort is not None:
            if reasoning_effort not in _REASONING_EFFORTS:
                raise ValueError("Unsupported reasoning effort.")
            payload["reasoning"] = {"effort": reasoning_effort}
        if schema is not None:
            json_schema = schema.model_json_schema()
            _close_schema_objects(json_schema)
            payload["response_format"] = {"type": "json_schema", "json_schema": {
                "name": schema.__name__, "strict": True, "schema": json_schema
            }}
            payload["provider"] = {"require_parameters": True}
        if reasoning_effort is not None:
            payload.setdefault("provider", {})["require_parameters"] = True
        if self._max_retries == 0:
            payload.setdefault("provider", {})["allow_fallbacks"] = False

        started = perf_counter()
        response = self._post(payload, started)
        duration = perf_counter() - started
        metrics = RequestMetrics(self.model_id, None, None, None, duration)
        try:
            data = response.json()
        except ValueError as error:
            metrics = replace(metrics, exception_type=type(error).__name__)
            raise OpenRouterError("OpenRouter returned an invalid JSON response.", metrics) from None
        if not isinstance(data, dict):
            raise OpenRouterError("OpenRouter returned an unexpected response format.", metrics)
        metrics = self._response_metrics(data, duration)
        choice = _first_choice(data)
        if data.get("error") or choice.get("error") or metrics.finish_reason == "error":
            raise OpenRouterError("OpenRouter reported a completion error.", metrics)
        if metrics.finish_reason == "length":
            raise OpenRouterError("OpenRouter reached the output token limit.", metrics)
        message = choice.get("message")
        reply = message.get("content") if isinstance(message, dict) else None
        if not isinstance(reply, str) or not reply.strip():
            raise OpenRouterError("OpenRouter returned no completion text.", metrics)
        return Completion(reply, metrics)

    def _response_metrics(self, data: dict, duration: float) -> RequestMetrics:
        usage = data.get("usage")
        if not isinstance(usage, dict):
            usage = {}
        cost = usage.get("cost")
        details = usage.get("completion_tokens_details")
        choice = _first_choice(data)
        return RequestMetrics(
            self._safe_label(data.get("model")) or self.model_id,
            _token_count(usage, "prompt_tokens"),
            _token_count(usage, "completion_tokens"),
            float(cost) if type(cost) in (float, int) else None,
            duration,
            provider=self._safe_label(data.get("provider")),
            finish_reason=self._safe_label(choice.get("finish_reason")),
            native_finish_reason=self._safe_label(choice.get("native_finish_reason")),
            reasoning_tokens=_token_count(details, "reasoning_tokens") if isinstance(details, dict) else None,
        )

    def _safe_label(self, value: object) -> str | None:
        if isinstance(value, str) and len(value) <= 160 and value.isprintable() and self._key not in value:
            return value
        return None

    def _post(self, payload: dict, started: float) -> httpx.Response:
        for attempt in range(self._max_retries + 1):
            response = None
            exception_type = None
            try:
                response = self._http.post(_ENDPOINT, json=payload)
            except httpx.TimeoutException as error:
                exception_type = type(error).__name__
                message, retryable = "OpenRouter request timed out.", True
            except (httpx.NetworkError, httpx.RemoteProtocolError) as error:
                exception_type = type(error).__name__
                message, retryable = "Could not communicate with OpenRouter.", True
            except httpx.RequestError as error:
                exception_type = type(error).__name__
                message, retryable = "OpenRouter request could not be sent.", False
            else:
                if response.is_success:
                    return response
                status = response.status_code
                message = {
                    401: "OpenRouter authentication failed (HTTP 401).",
                    403: "OpenRouter denied access (HTTP 403).",
                    429: "OpenRouter rate limit reached (HTTP 429).",
                }.get(status, f"OpenRouter request failed (HTTP {status}).")
                retryable = status in _RETRYABLE
            if not retryable or attempt == self._max_retries:
                duration = perf_counter() - started
                data = {}
                if response is not None:
                    try:
                        body = response.json()
                    except ValueError:
                        pass
                    else:
                        if isinstance(body, dict):
                            data = body
                metrics = replace(self._response_metrics(data, duration), exception_type=exception_type)
                raise OpenRouterError(message, metrics) from None
            sleep(0.25 * 2**attempt)
        raise AssertionError("Retry loop did not return or raise.")


def _token_count(usage: dict, key: str) -> int | None:
    value = usage.get(key)
    return value if type(value) is int and value >= 0 else None


def _first_choice(data: dict) -> dict:
    choices = data.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        return choices[0]
    return {}


def _close_schema_objects(node: dict) -> None:
    """Close fixed-shape objects, including nested Pydantic model definitions."""
    properties = node.get("properties")
    if isinstance(properties, dict):
        node.setdefault("additionalProperties", False)
        for schema in properties.values():
            _close_schema_objects(schema)
    for schema in node.get("$defs", {}).values():
        _close_schema_objects(schema)
    if isinstance(node.get("items"), dict):
        _close_schema_objects(node["items"])
    for key in ("anyOf", "oneOf", "allOf", "prefixItems"):
        for schema in node.get(key, []):
            _close_schema_objects(schema)
