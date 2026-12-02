"""The live evaluation judge's client: judge calls through the shared LLM gateway (route-live-evaluation-through-gateway,
design.md D1, D6).

`run_judge` drives an Ollama-shaped `chat_stream(model=, messages=, options=, think=, format=)`. `BoundJudge` speaks
that contract and sends one non-streaming OpenAI-compatible request to the gateway on the evaluator group:
- the rubric's JSON schema as `response_format`, retried once as `json_object` when the provider rejects
  `json_schema` (the rubric parser validates the JSON either way);
- `temperature` and `seed` from the options;
- `reasoning_effort: "none"` when thinking is turned off (LiteLLM maps it to Ollama's `think: false`);
- the turn and session headers, so usage can be attributed.

It yields one final chunk carrying the content, Ollama-style token counts, and `gateway_metrics` (the worker-measured
latency, the tokens, and the concrete model from `x-litellm-model-name`).

Errors keep the meanings the worker already acts on:
- a connect error, a timeout or a 5xx raises `OllamaUnreachable`: the tick pauses and the evaluation waits;
- a 401 or 403 raises `ProviderError`: an error judgement, not retried;
- any other 4xx raises `ModelBackendError`.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx

from app.ollama.client import OllamaUnreachable
from app.providers.errors import ModelBackendError, ProviderError


class GatewayJudgeClient:
    """One HTTP client to the gateway, with the platform evaluator key; `bind()` gives a judge for one call."""

    def __init__(self, base_url: str, key: str, *, timeout_s: float = 300.0,
                 transport: httpx.AsyncBaseTransport | None = None, redact: Callable[[str], str] | None = None):
        # an error message is redacted before it can reach a stored judgement: the platform's known provider secrets
        # (`redact`), and this client's own gateway key, which a gateway refusal may echo
        own = key

        def scrub(text: str) -> str:
            text = (redact or (lambda t: t))(text)
            return text.replace(own, "[REDACTED]") if own else text

        self._scrub = scrub
        self._client = httpx.AsyncClient(base_url=base_url.rstrip("/"), timeout=timeout_s, transport=transport,
                                         headers={"Authorization": f"Bearer {key}"})

    def bind(self, group: str, *, turn_id: str | None = None, session_id: str | None = None) -> BoundJudge:
        headers = {}
        if turn_id:
            headers["x-eval-turn-id"] = str(turn_id)
        if session_id:
            headers["x-eval-session-id"] = str(session_id)
        return BoundJudge(self._client, group, headers, self._scrub)

    async def aclose(self) -> None:
        await self._client.aclose()


class BoundJudge:
    def __init__(self, client: httpx.AsyncClient, group: str, headers: dict[str, str],
                 scrub: Callable[[str], str] = lambda t: t):
        self._client, self.group, self._headers, self._scrub = client, group, headers, scrub
        self.last: dict[str, Any] = {}

    async def chat_stream(self, *, model: str, messages: list[dict], options: dict | None = None,
                          think: bool | None = None, format: Any = None, **_ignored) -> AsyncIterator[dict]:
        body: dict[str, Any] = {"model": self.group, "messages": messages, "stream": False}
        opts = options or {}
        for name in ("temperature", "seed", "top_p"):
            if name in opts:
                body[name] = opts[name]
        if think is False:
            body["reasoning_effort"] = "none"
        if isinstance(format, dict):
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "rubric", "schema": format}}
        elif format == "json":
            body["response_format"] = {"type": "json_object"}

        t0 = time.monotonic()
        resp = await self._post(body)
        if resp.status_code == 400 and body.get("response_format", {}).get("type") == "json_schema" \
                and "response_format" in resp.text:
            body["response_format"] = {"type": "json_object"}  # a provider without json_schema support
            resp = await self._post(body)
        latency_ms = (time.monotonic() - t0) * 1000
        _raise_for(resp, self.group, self._scrub)
        data = resp.json()
        message = ((data.get("choices") or [{}])[0].get("message") or {})
        usage = data.get("usage") or {}
        concrete = resp.headers.get("x-litellm-model-name") or data.get("model") or self.group
        self.last = {"via": "gateway", "group": self.group, "model": concrete, "latency_ms": round(latency_ms, 1),
                     "prompt_tokens": usage.get("prompt_tokens"), "completion_tokens": usage.get("completion_tokens")}
        yield {"message": {"role": "assistant", "content": message.get("content") or ""}, "done": True,
               "model": concrete, "prompt_eval_count": usage.get("prompt_tokens"),
               "eval_count": usage.get("completion_tokens"), "total_duration": int(latency_ms * 1e6),
               "gateway_metrics": dict(self.last)}

    async def _post(self, body: dict) -> httpx.Response:
        try:
            return await self._client.post("/chat/completions", json=body, headers=self._headers)
        except (httpx.ConnectError, httpx.TimeoutException, httpx.RemoteProtocolError) as exc:
            raise OllamaUnreachable(self._scrub(f"the gateway could not be reached: {exc}")) from None


def _raise_for(resp: httpx.Response, group: str, scrub: Callable[[str], str]) -> None:
    if resp.status_code < 400:
        return
    try:
        err = resp.json().get("error") or resp.json().get("detail") or resp.text
    except ValueError:
        err = resp.text
    message = scrub(str(err.get("message") if isinstance(err, dict) else err))[:500]
    if resp.status_code >= 500:
        raise OllamaUnreachable(f"the gateway answered {resp.status_code} for {group}: {message}")
    if resp.status_code in (401, 403):
        raise ProviderError(f"the gateway refused the judge call on {group} ({resp.status_code}): {message}",
                            resp.status_code, provider="gateway")
    raise ModelBackendError(f"the gateway rejected the judge call on {group} ({resp.status_code}): {message}",
                            resp.status_code)
