import json

import httpx
import pytest
from pydantic import BaseModel

from src.llm_client import OpenRouterClient, OpenRouterError
from src.schemas import Slide

TEST_KEY = "mock-secret-do-not-display"


class Answer(BaseModel):
    slide: int
    title: str


@pytest.fixture
def env_path(tmp_path):
    path = tmp_path / "client.env"
    path.write_text(
        f"OPENROUTER_API_KEY={TEST_KEY}\nOPENROUTER_MODEL=example/test-model\n",
        encoding="utf-8",
    )
    return path


def reply(content):
    return httpx.Response(200, json={
        "model": "example/test-model",
        "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 4, "cost": 0.00001},
    })


def test_text_and_metrics(env_path):
    def handle(request):
        assert request.headers["Authorization"] == f"Bearer {TEST_KEY}"
        payload = json.loads(request.content)
        assert payload["model"] == "example/test-model"
        assert payload["messages"] == [{"role": "user", "content": "Say OK."}]
        assert payload["provider"]["allow_fallbacks"] is False
        assert "reasoning" not in payload
        return reply("OK")

    with OpenRouterClient(env_path=env_path, max_retries=0, transport=httpx.MockTransport(handle)) as client:
        result = client.complete("Say OK.")
    assert result.content == "OK"
    assert result.metrics.model_id == "example/test-model"
    assert (result.metrics.input_tokens, result.metrics.output_tokens) == (10, 4)
    assert result.metrics.cost == 0.00001
    assert result.metrics.duration_seconds >= 0


def test_strict_schema_and_multiple_slides(env_path):
    def handle(request):
        payload = json.loads(request.content)
        assert payload["provider"]["require_parameters"] is True
        response_format = payload["response_format"]
        assert response_format["type"] == "json_schema"
        assert response_format["json_schema"]["strict"] is True
        assert response_format["json_schema"]["schema"]["additionalProperties"] is False
        parts = payload["messages"][0]["content"]
        assert [part["type"] for part in parts] == ["text", "text", "image_url", "text", "image_url"]
        assert parts[1]["text"] == "Slide 2\nEmbedded text:\nA title"
        assert parts[3]["text"] == "Slide 7\nEmbedded text:\n"
        assert parts[2]["image_url"]["url"] == "data:image/png;base64,YQ=="
        assert parts[4]["image_url"]["url"] == "data:image/png;base64,Yg=="
        return reply('{"slide":2,"title":"A title"}')

    slides = [Slide(2, "A title", b"a", 1, 1), Slide(7, "", b"b", 1, 1)]
    with OpenRouterClient(env_path=env_path, transport=httpx.MockTransport(handle)) as client:
        result = client.complete_structured("Read the title.", Answer, slides=slides)
    assert result.content == Answer(slide=2, title="A title")


@pytest.mark.parametrize("content", [
    TEST_KEY,
    '{"slide":"2","title":"coerced"}',
    '{"slide":2,"title":"valid","extra":1}',
])
def test_invalid_structured_output_is_redacted(env_path, content):
    with OpenRouterClient(env_path=env_path, transport=httpx.MockTransport(lambda _: reply(content))) as client:
        with pytest.raises(OpenRouterError, match="invalid JSON") as error:
            client.complete_structured("Read the title.", Answer)
    assert TEST_KEY not in str(error.value)
    assert error.value.metrics.output_tokens == 4


def test_invalid_api_response_json(env_path):
    transport = httpx.MockTransport(lambda _: httpx.Response(200, text=TEST_KEY))
    with OpenRouterClient(env_path=env_path, transport=transport) as client:
        with pytest.raises(OpenRouterError, match="invalid JSON response") as error:
            client.complete("Say OK.")
    assert TEST_KEY not in str(error.value)


def test_authentication_failure_is_not_retried(env_path):
    calls = 0

    def handle(_):
        nonlocal calls
        calls += 1
        return httpx.Response(401, text=TEST_KEY)

    with OpenRouterClient(env_path=env_path, transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(OpenRouterError, match="authentication failed") as error:
            client.complete("Say OK.")
    assert calls == 1
    assert TEST_KEY not in str(error.value)


def test_rate_limit_retries_up_to_budget(env_path, monkeypatch):
    sleeps = []
    monkeypatch.setattr("src.llm_client.sleep", sleeps.append)
    responses = iter([httpx.Response(429), httpx.Response(429), reply("OK")])
    transport = httpx.MockTransport(lambda _: next(responses))
    with OpenRouterClient(env_path=env_path, max_retries=2, transport=transport) as client:
        assert client.complete("Say OK.").content == "OK"
    assert sleeps == [0.25, 0.5]


def test_timeout_uses_configured_value_and_stops_with_zero_retries(env_path):
    calls = 0

    def handle(request):
        nonlocal calls
        calls += 1
        assert request.extensions["timeout"]["read"] == 2.5
        raise httpx.ReadTimeout(TEST_KEY, request=request)

    with OpenRouterClient(env_path=env_path, timeout=2.5, max_retries=0,
                          transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(OpenRouterError, match="timed out") as error:
            client.complete("Say OK.")
    assert calls == 1
    assert TEST_KEY not in str(error.value)
    assert error.value.metrics.duration_seconds >= 0
    assert error.value.metrics.exception_type == "ReadTimeout"


def test_reasoning_effort_is_per_call_and_diagnostics_are_safe(env_path):
    payloads = []

    def handle(request):
        payloads.append(json.loads(request.content))
        return httpx.Response(200, json={
            "provider": "Example Provider",
            "choices": [{
                "message": {"content": "OK"},
                "finish_reason": "stop",
                "native_finish_reason": TEST_KEY,
            }],
            "usage": {"completion_tokens_details": {"reasoning_tokens": 0}},
        })

    transport = httpx.MockTransport(handle)
    with OpenRouterClient(env_path=env_path, max_retries=0, transport=transport) as client:
        result = client.complete("Say OK.", reasoning_effort="none")
        client.complete("Say OK.")
    assert payloads[0]["reasoning"] == {"effort": "none"}
    assert payloads[0]["provider"] == {"require_parameters": True, "allow_fallbacks": False}
    assert "reasoning" not in payloads[1]
    assert result.metrics.provider == "Example Provider"
    assert result.metrics.finish_reason == "stop"
    assert result.metrics.native_finish_reason is None
    assert result.metrics.reasoning_tokens == 0
    assert TEST_KEY not in repr(result.metrics)


def test_truncated_response_keeps_diagnostics(env_path):
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json={
        "provider": "Example Provider",
        "choices": [{"finish_reason": "length", "native_finish_reason": "MAX_TOKENS"}],
        "usage": {"completion_tokens_details": {"reasoning_tokens": 42}},
    }))
    with OpenRouterClient(env_path=env_path, transport=transport) as client:
        with pytest.raises(OpenRouterError, match="output token limit") as error:
            client.complete("Say OK.")
    assert error.value.metrics.provider == "Example Provider"
    assert error.value.metrics.finish_reason == "length"
    assert error.value.metrics.native_finish_reason == "MAX_TOKENS"
    assert error.value.metrics.reasoning_tokens == 42


@pytest.mark.parametrize(
    ("content", "finish", "expected"),
    [
        ('{"claims":[]}', "stop", [("missing", ("company",), "string")]),
        ('{"company":1,"claims":[{"state":"actual","value":"1"}]}', "stop",
         [("string_type", ("company",), "string"), ("int_type", ("claims", 0, "value"), "integer")]),
        ('{"company":"A","claims":[{"state":"guess","value":1}]}', "stop",
         [("literal_error", ("claims", 0, "state"), 'One of "actual", "forecast"')]),
        ('{"company":', "stop", [("json_invalid", (), "Valid JSON object")]),
        ('{"company":"A","claims":[', "length",
         [("truncated", (), "Complete JSON object"), ("json_invalid", (), "Valid JSON object")]),
    ],
)
def test_local_diagnostic_includes_safe_paths_and_metrics(env_path, tmp_path, content, finish, expected):
    from typing import Literal

    class Claim(BaseModel):
        state: Literal["actual", "forecast"]
        value: int

    class Result(BaseModel):
        company: str
        claims: list[Claim]

    def handle(_):
        return httpx.Response(200, json={
            "provider": "Wafer", "choices": [{"message": {"content": content},
                                               "finish_reason": finish, "native_finish_reason": finish}],
            "usage": {"prompt_tokens": 13, "completion_tokens": 50, "total_tokens": 63,
                      "completion_tokens_details": {"reasoning_tokens": 0}},
        })

    folder = tmp_path / "diagnostics"
    with OpenRouterClient(env_path=env_path, max_retries=0, diagnostic_dir=folder,
                          transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(OpenRouterError) as captured:
            client.complete_structured("Score.", Result, max_tokens=50)
    error = captured.value
    assert [(issue.code, issue.path, issue.expected) for issue in error.validation_issues] == expected
    logs = list(folder.glob("*.json"))
    assert logs == [error.diagnostic_path]
    saved = json.loads(logs[0].read_text(encoding="utf-8"))
    assert saved["model_response"] == content
    assert saved["metrics"]["provider"] == "Wafer"
    assert saved["metrics"]["finish_reason"] == saved["metrics"]["native_finish_reason"] == finish
    assert saved["metrics"]["output_token_limit"] == 50
    assert saved["metrics"]["input_tokens"] == 13 and saved["metrics"]["output_tokens"] == 50
    assert saved["metrics"]["reasoning_tokens"] == 0 and saved["metrics"]["total_tokens"] == 63
    assert all(issue["message"] for issue in saved["issues"])


def test_diagnostic_content_redacts_echoed_credentials(env_path, tmp_path):
    raw = f'{{"slide":"wrong","title":"{TEST_KEY}","Authorization":"Bearer unrelated-password",' \
          '"api_key":"different-provider-key","notes":"use ghp_1234567890abcdefghijklmnop"'
    transport = httpx.MockTransport(lambda _: reply(raw))
    with OpenRouterClient(env_path=env_path, diagnostic_dir=tmp_path, transport=transport) as client:
        with pytest.raises(OpenRouterError) as captured:
            client.complete_structured("Read the title.", Answer)
    saved = captured.value.diagnostic_path.read_text(encoding="utf-8")
    for secret in (TEST_KEY, "unrelated-password", "different-provider-key", "ghp_1234567890abcdefghijklmnop"):
        assert secret not in saved and secret not in str(captured.value)
    assert '"slide":' in json.loads(saved)["model_response"]
