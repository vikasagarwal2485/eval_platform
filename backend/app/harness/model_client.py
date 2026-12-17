"""Gateway-only model access for hosted agents (spec `agent-harness-runtime`, "Every model call is made through the
gateway with a platform-held credential"; design.md D4).

A thin httpx client for the gateway's OpenAI-shaped `/chat/completions`, deliberately not litellm or LangChain: the
request shape stays explicit and the backend's dependencies small. It is addressed only ever to the calling agent's
own task-scoped model group (or its staged candidate group), authenticated with that agent's scoped virtual key, and
names at most that slot's own fallback group (`{"fallbacks": ["<group>__fallback"]}` - the gateway REST endpoint
takes the group name unprefixed, as `reasoning_agent.py` documents). The concrete model that answered is read from
the `x-litellm-model-name` response header, falling back to the group name, so a call is never recorded without one.

This is the only place the scoped key is decrypted (design.md Risks: "single-caller discipline").
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx

from app.core import secrets


class GatewayError(RuntimeError):
    """A model call the gateway rejected or could not complete. The turn ends with status `error` naming it; no
    direct provider call is ever attempted instead."""


@dataclass
class ToolCall:
    name: str
    args: dict[str, Any]
    id: str | None = None


@dataclass
class ChatResult:
    content: str
    model: str
    prompt_tokens: int | None
    completion_tokens: int | None
    thinking: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    started_at: str = ""
    ended_at: str = ""
    latency_ms: float = 0.0
    # add-tiered-model-routing (design.md D6): `harness.tier.*` attributes a tiered call's span carries.
    harness_attributes: dict = field(default_factory=dict)
    # The messages as they were actually sent - after the `pre_model` policies - so the call's span shows exactly
    # what the model saw (set by `RunContext.chat`).
    sent_messages: list[dict] | None = None


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _parse_tool_calls(message: dict) -> list[ToolCall]:
    out: list[ToolCall] = []
    for tc in message.get("tool_calls") or []:
        fn = tc.get("function") or {}
        raw = fn.get("arguments")
        if isinstance(raw, dict):
            args = raw
        else:
            try:
                args = json.loads(raw or "{}")
            except (json.JSONDecodeError, TypeError):
                # An unparseable call is not a tool call at all (LangChain files it under `invalid_tool_calls`,
                # which the router script never reads) - the router falls back to recovering it from the text.
                continue
        if not isinstance(args, dict):
            continue
        out.append(ToolCall(name=fn.get("name") or "", args=args, id=tc.get("id")))
    return out


def _content_text(content) -> str:
    if isinstance(content, list):  # content blocks
        return "".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in content)
    return content or ""


class GatewayModelClient:
    def __init__(
        self,
        base_url: str,
        key_ciphertext: bytes,
        *,
        secret_key: str | None,
        timeout_s: float = 300.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self._base_url = base_url.rstrip("/")
        self._key_ciphertext = key_ciphertext
        self._secret_key = secret_key
        self._timeout_s = timeout_s
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            try:
                key = secrets.decrypt(self._key_ciphertext, secret_key=self._secret_key)
            except (secrets.PlaygroundSecretsDisabled, ValueError) as exc:
                raise GatewayError(f"the agent's scoped gateway key cannot be used: {exc}") from None
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                timeout=self._timeout_s,
                transport=self._transport,
                headers={"Authorization": f"Bearer {key}"},
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def chat(
        self,
        group: str,
        messages: list[dict],
        *,
        fallback_group: str | None = None,
        tools: list[dict] | None = None,
        tool_choice: Any = None,
    ) -> ChatResult:
        body: dict[str, Any] = {"model": group, "messages": messages}
        if fallback_group:
            body["fallbacks"] = [fallback_group]
        if tools:
            body["tools"] = tools
        if tool_choice is not None:
            body["tool_choice"] = tool_choice
        started_at, t0 = _now_iso(), time.monotonic()
        try:
            resp = await self._http().post("/chat/completions", json=body)
        except httpx.TimeoutException as exc:
            raise GatewayError(f"the gateway did not answer the '{group}' call in time: {exc}") from None
        except httpx.HTTPError as exc:
            raise GatewayError(f"the gateway is unreachable for the '{group}' call: {exc}") from None
        if resp.status_code >= 400:
            detail = resp.text[:500]
            try:
                err = resp.json().get("error")
                if isinstance(err, dict):
                    detail = err.get("message") or detail
                elif err:
                    detail = str(err)
            except ValueError:
                pass
            raise GatewayError(f"the gateway rejected the '{group}' call ({resp.status_code}): {detail}")
        try:
            data = resp.json()
            message = data["choices"][0]["message"]
        except (ValueError, KeyError, IndexError, TypeError):
            raise GatewayError(f"the gateway returned an unreadable response for the '{group}' call") from None
        usage = data.get("usage") or {}
        return ChatResult(
            content=_content_text(message.get("content")),
            model=resp.headers.get("x-litellm-model-name") or group,
            prompt_tokens=usage.get("prompt_tokens"),
            completion_tokens=usage.get("completion_tokens"),
            thinking=message.get("reasoning_content") or None,
            tool_calls=_parse_tool_calls(message),
            started_at=started_at,
            ended_at=_now_iso(),
            latency_ms=(time.monotonic() - t0) * 1000,
        )
