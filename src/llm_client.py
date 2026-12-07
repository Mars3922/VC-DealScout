"""Manage OpenRouter configuration, multimodal requests, and usage metadata."""

from base64 import b64encode
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, replace
import json
from pathlib import Path
import re
from time import perf_counter, sleep
from typing import Generic, TypeVar
from uuid import uuid4

import httpx
from dotenv import dotenv_values
from pydantic import BaseModel, ValidationError

from .schemas import Slide

_ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
_RETRYABLE = {408, 429, 500, 502, 503, 504}
_Schema = TypeVar("_Schema", bound=BaseModel)
_Content = TypeVar("_Content")
_REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
_CREDENTIAL = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)|"
    r"\b(?:sk-or-v1-|sk-(?:proj-|ant-)?|github_pat_|gh[pousr]_)[A-Za-z0-9_-]{12,}|"
    r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\bBearer\s+[^\s,;\]}\x22]+|"
    r"""["']?\b(?:authorization|[a-z0-9_-]*api[_-]?key|[a-z0-9_-]*token|password|"""
    r"""[a-z0-9_-]*secret)\b["']?\s*[:=]\s*(?:"(?:\\.|[^"\\])*"?|'(?:\\.|[^'\\])*'?|[^\s,}\]]+)""",
    re.IGNORECASE,
)
_SAFE_MESSAGES = {
    "missing": "Required field is missing.",
    "extra_forbidden": "Field is not in the schema.",
    "string_type": "Expected a JSON string.",
    "int_type": "Expected a JSON integer.",
    "float_type": "Expected a JSON number.",
    "bool_type": "Expected a JSON boolean.",
    "list_type": "Expected a JSON array.",
    "dict_type": "Expected a JSON object.",
    "model_type": "Expected a JSON object.",
    "enum": "Value is outside the allowed enumeration.",
    "literal_error": "Value does not match an allowed literal.",
    "json_invalid": "Response content is not valid JSON.",
    "truncated": "The model stopped at the output limit before a complete response.",
}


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
    output_token_limit: int | None = None
    total_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    code: str
    path: tuple[str | int, ...]
    expected: str
    message: str


@dataclass(frozen=True, slots=True)
class Completion(Generic[_Content]):
    content: _Content
    metrics: RequestMetrics


class OpenRouterError(RuntimeError):
    def __init__(self, message: str, metrics: RequestMetrics | None = None, *,
                 validation_issues: tuple[ValidationIssue, ...] = (), diagnostic_path: Path | None = None):
        super().__init__(message)
        self.metrics = metrics
        self.validation_issues = validation_issues
        self.diagnostic_path = diagnostic_path


class OpenRouterClient:
    """An HTTP client reusable across calls. Close it with a with block."""

    def __init__(
        self,
        *,
        env_path: str | Path = ".env",
        timeout: float | httpx.Timeout = 30.0,
        max_retries: int = 2,
        transport: httpx.BaseTransport | None = None,
        diagnostic_dir: str | Path | None = None,
        pinned_provider: str | None = None,
        observe_retry: Callable[[str, RequestMetrics], None] | None = None,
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
        self._secrets = tuple(value for name, value in settings.items()
                              if value and re.search(r"key|token|password|secret|authorization", name, re.I))
        self._diagnostic_dir = Path(diagnostic_dir) if diagnostic_dir is not None else None
        self._max_retries = max_retries
        self._pinned_provider = pinned_provider
        self._observe_retry = observe_retry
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
        parse_response: Callable[[str], _Schema] | None = None,
        observe_response: Callable[[str | None, RequestMetrics], None] | None = None,
    ) -> Completion[_Schema]:
        result = self._request(prompt, slides, max_tokens, schema, reasoning_effort=reasoning_effort,
                               observe_response=observe_response)
        try:
            parsed = (parse_response(result.content) if parse_response else
                      schema.model_validate_json(result.content, strict=True, extra="forbid"))
        except ValidationError as error:
            issues = self._validation_issues(schema, error, detailed=observe_response is not None)
            raise self._invalid_completion(
                "OpenRouter returned invalid JSON or JSON that does not match the schema.",
                replace(result.metrics, exception_type=type(error).__name__),
                schema, result.content, issues,
            ) from None
        except ValueError as error:
            raise self._invalid_completion(
                "OpenRouter response could not be validated.",
                replace(result.metrics, exception_type=type(error).__name__), schema, result.content,
                (ValidationIssue("response_validation", (), "object", "Response normalization failed."),),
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
        observe_response: Callable[[str | None, RequestMetrics], None] | None = None,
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
        if self._max_retries == 0 or self._pinned_provider:
            payload.setdefault("provider", {})["allow_fallbacks"] = False
        if self._pinned_provider:
            payload["provider"]["only"] = [self._pinned_provider]

        started = perf_counter()
        response, duration = self._post(payload, started)
        metrics = RequestMetrics(self.model_id, None, None, None, duration, output_token_limit=max_tokens)
        try:
            data = response.json()
        except ValueError as error:
            metrics = replace(metrics, exception_type=type(error).__name__)
            raise OpenRouterError("OpenRouter returned an invalid JSON response.", metrics) from None
        if not isinstance(data, dict):
            raise OpenRouterError("OpenRouter returned an unexpected response format.", metrics)
        metrics = self._response_metrics(data, duration, max_tokens)
        choice = _first_choice(data)
        message = choice.get("message")
        reply = message.get("content") if isinstance(message, dict) else None
        if observe_response:
            observe_response(self._redact(reply) if isinstance(reply, str) else None, metrics)
        if data.get("error") or choice.get("error") or metrics.finish_reason == "error":
            raise OpenRouterError("OpenRouter reported a completion error.", metrics)
        if metrics.finish_reason == "length":
            if schema is not None:
                issue = ValidationIssue("truncated", (), "Complete JSON object", _SAFE_MESSAGES["truncated"])
                issues = (issue,)
                if isinstance(reply, str) and reply.strip():
                    try:
                        schema.model_validate_json(reply, strict=True, extra="forbid")
                    except ValidationError as error:
                        issues += self._validation_issues(schema, error, detailed=observe_response is not None)
                raise self._invalid_completion(
                    "OpenRouter reached the output token limit.", metrics, schema, reply, issues,
                ) from None
            raise OpenRouterError("OpenRouter reached the output token limit.", metrics)
        if not isinstance(reply, str) or not reply.strip():
            if schema is not None:
                raise self._invalid_completion(
                    "OpenRouter returned no completion text.", metrics, schema, reply,
                    (ValidationIssue("empty_content", (), "JSON object", "The model returned no JSON text."),),
                ) from None
            raise OpenRouterError("OpenRouter returned no completion text.", metrics)
        return Completion(reply, metrics)

    def redact_diagnostic(self, text: str) -> str:
        """Remove known credentials and credential patterns before local persistence."""
        return self._redact(text)

    def _redact(self, text: str) -> str:
        for secret in sorted({self._key, *self._secrets}, key=len, reverse=True):
            text = text.replace(secret, "[REDACTED]")
            text = text.replace(json.dumps(secret)[1:-1], "[REDACTED]")
        return _CREDENTIAL.sub("[REDACTED CREDENTIAL]", text)

    def _validation_issues(
        self, schema: type[BaseModel], error: ValidationError, *, detailed: bool = False,
    ) -> tuple[ValidationIssue, ...]:
        root = schema.model_json_schema()
        issues = []
        for row in error.errors(include_url=False, include_context=False, include_input=False):
            location = row["loc"]
            path = tuple(part if isinstance(part, int) else self._redact(str(part)) for part in location)
            code = row["type"]
            message = _SAFE_MESSAGES.get(code, "Value failed a schema constraint.")
            if code == "value_error":
                known = {
                    "Value error, Numerical claims must cite slides from their parent fact.",
                    "Value error, Missing information cannot carry a citation or verification result.",
                    "Value error, Cited evidence requires at least one slide number.",
                    "Value error, A fact has a null value exactly when it is missing.",
                }
                message = row["msg"] if row["msg"] in known else "A cross-field validation rule failed."
            if detailed:
                message = self._redact(row["msg"])
            issues.append(ValidationIssue(code, path, _expected_at(root, location, code), message))
        return tuple(issues)

    def _invalid_completion(self, message, metrics, schema, reply, issues) -> OpenRouterError:
        path = None
        if self._diagnostic_dir is not None:
            try:
                self._diagnostic_dir.mkdir(parents=True, exist_ok=True)
                destination = self._diagnostic_dir / f"validation-{uuid4().hex}.json"
                with destination.open("x", encoding="utf-8") as stream:
                    json.dump({
                        "schema": schema.__name__, "metrics": asdict(metrics),
                        "issues": [asdict(issue) for issue in issues],
                        "model_response": self._redact(reply) if isinstance(reply, str) else None,
                    }, stream, ensure_ascii=False, indent=2)
                    stream.write("\n")
                path = destination
            except OSError:
                message += " The local diagnostic could not be saved."
        return OpenRouterError(message, metrics, validation_issues=issues, diagnostic_path=path)

    def _response_metrics(self, data: dict, duration: float, max_tokens: int) -> RequestMetrics:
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
            output_token_limit=max_tokens,
            total_tokens=_token_count(usage, "total_tokens"),
        )

    def _safe_label(self, value: object) -> str | None:
        if isinstance(value, str) and len(value) <= 160 and value.isprintable() and self._redact(value) == value:
            return value
        return None

    def _post(self, payload: dict, started: float) -> tuple[httpx.Response, float]:
        for attempt in range(self._max_retries + 1):
            attempt_started = perf_counter() if self._observe_retry else started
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
                    return response, perf_counter() - attempt_started
                status = response.status_code
                message = {
                    401: "OpenRouter authentication failed (HTTP 401).",
                    403: "OpenRouter denied access (HTTP 403).",
                    429: "OpenRouter rate limit reached (HTTP 429).",
                }.get(status, f"OpenRouter request failed (HTTP {status}).")
                retryable = status in _RETRYABLE
            duration = perf_counter() - attempt_started
            data = {}
            if response is not None:
                try:
                    body = response.json()
                except ValueError:
                    pass
                else:
                    if isinstance(body, dict):
                        data = body
            metrics = replace(self._response_metrics(data, duration, payload["max_tokens"]), exception_type=exception_type)
            if not retryable or attempt == self._max_retries:
                raise OpenRouterError(message, metrics) from None
            if self._observe_retry:
                self._observe_retry(message, metrics)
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


def _expected_at(schema: dict, location: tuple, code: str) -> str:
    if code == "extra_forbidden":
        return "No extra field"
    if code == "json_invalid":
        return "Valid JSON object"
    definitions = schema.get("$defs", {})

    def resolve(node):
        if "$ref" in node:
            return definitions.get(node["$ref"].rsplit("/", 1)[-1], node)
        return node

    node = schema
    for part in location:
        node = resolve(node)
        candidates = [node, *(resolve(choice) for choice in node.get("anyOf", []))]
        if isinstance(part, int):
            node = next((candidate["items"] for candidate in candidates if "items" in candidate), {})
        else:
            node = next((candidate["properties"][part] for candidate in candidates
                         if part in candidate.get("properties", {})), {})
    node = resolve(node)
    if "enum" in node:
        return "One of " + ", ".join(json.dumps(value, ensure_ascii=False) for value in node["enum"])
    if "const" in node:
        return json.dumps(node["const"], ensure_ascii=False)
    if "anyOf" in node:
        return " or ".join(str(resolve(item).get("type", "schema value")) for item in node["anyOf"])
    return str(node.get("type", "Value satisfying the schema constraints"))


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
