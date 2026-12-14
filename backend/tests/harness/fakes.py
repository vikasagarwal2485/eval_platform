"""Fakes for the hosted runtime's seams: the gateway's `/chat/completions`, the context classifier, and a direct way
to create a hosted agent with an active revision (without going through registration)."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field

import httpx

from app.config import Settings
from app.core.events import EventHub
from app.core.secrets import encrypt
from app.harness.hashing import content_hash
from app.harness.runtime import HarnessRuntime
from app.harness.spec import AgentSpec
from app.models import Agent, AgentSpecRevision

SECRET = "test-secret"
GATEWAY_URL = "http://gateway.local"


def settings(**over) -> Settings:
    base = dict(gateway_url=GATEWAY_URL, playground_secret_key=SECRET, ollama_base_url="http://ollama.local")
    base.update(over)
    return Settings(**base)


@dataclass
class Reply:
    content: str = ""
    model: str | None = None  # the concrete model header; None = omit the header
    thinking: str | None = None
    prompt_tokens: int | None = 10
    completion_tokens: int | None = 5
    tool_calls: list[dict] | None = None  # [{"name": ..., "arguments": {...} | "raw json"}]
    status: int = 200
    error: str | None = None
    delay_s: float = 0.0


def tool_call(name: str, arguments) -> dict:
    return {"name": name, "arguments": arguments}


@dataclass
class FakeGateway:
    """Answers `/chat/completions`. `script` is either a list of replies consumed in order, or a function of the
    request body returning a Reply."""

    script: list[Reply] | Callable[[dict], Reply] = field(default_factory=list)
    requests: list[dict] = field(default_factory=list)
    auth: list[str] = field(default_factory=list)

    def _next(self, body: dict) -> Reply:
        if callable(self.script):
            return self.script(body)
        if not self.script:
            raise AssertionError(f"unexpected gateway call: {body}")
        return self.script.pop(0)

    async def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/chat/completions", request.url.path
        body = json.loads(request.content)
        self.requests.append(body)
        self.auth.append(request.headers.get("authorization", ""))
        reply = self._next(body)
        if reply.delay_s:
            import asyncio

            await asyncio.sleep(reply.delay_s)
        if reply.status >= 400:
            return httpx.Response(reply.status, json={"error": {"message": reply.error or "boom"}})
        message: dict = {"role": "assistant", "content": reply.content}
        if reply.thinking is not None:
            message["reasoning_content"] = reply.thinking
        if reply.tool_calls:
            message["tool_calls"] = [
                {
                    "id": f"call_{i}",
                    "type": "function",
                    "function": {
                        "name": tc["name"],
                        "arguments": tc["arguments"] if isinstance(tc["arguments"], str) else json.dumps(tc["arguments"]),
                    },
                }
                for i, tc in enumerate(reply.tool_calls)
            ]
        usage = {}
        if reply.prompt_tokens is not None:
            usage["prompt_tokens"] = reply.prompt_tokens
        if reply.completion_tokens is not None:
            usage["completion_tokens"] = reply.completion_tokens
        headers = {"x-litellm-model-name": reply.model} if reply.model else {}
        return httpx.Response(200, json={"choices": [{"message": message}], "usage": usage}, headers=headers)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


def classifier_transport(results: dict | Callable[[str], dict], calls: list | None = None,
                         versions: dict[str, str] | None = None, taxonomy: str | None = None) -> httpx.MockTransport:
    """A fake classifier server: `POST /classify` answers `results`; `GET /tasks` lists `versions` (head -> bundle
    version), or answers 404 like a server from before versions existed; `GET /taxonomy` reports `taxonomy` as its
    hash (404 when None)."""
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path.endswith("/taxonomy"):
            return httpx.Response(200, json={"version": 2, "hash": taxonomy}) if taxonomy else httpx.Response(404)
        if request.method == "GET" and request.url.path.endswith("/tasks"):
            if versions is None:
                return httpx.Response(404)
            return httpx.Response(200, json={"tasks": [{"task": h, "labels": [], "version": v}
                                                       for h, v in versions.items()]})
        text = json.loads(request.content)["text"]
        if calls is not None:
            calls.append((str(request.url), text))
        data = results(text) if callable(results) else results
        return httpx.Response(200, json={"results": data})

    return httpx.MockTransport(handler)


def make_hosted(session, spec: dict, *, status: str = "active", key: str = "sk-scoped", number: int = 1) -> Agent:
    parsed = AgentSpec.model_validate(spec)
    agent = Agent(
        name=parsed.name, kind=parsed.profile, declared_models=parsed.declared_models(), token_hash="h",
        token_prefix=parsed.name[:8], eval_config={}, provider_acks={}, runtime="hosted",
        playground_gateway_key_enc=encrypt(key, secret_key=SECRET),
        handoff_agent_names=list(getattr(parsed.driver, "handoff_targets", []) or []),
    )
    session.add(agent)
    session.flush()
    rev = AgentSpecRevision(agent_id=agent.id, number=number, spec=parsed.normalized(),
                            spec_hash=content_hash(parsed.normalized()), status=status)
    session.add(rev)
    session.flush()
    if status == "active":
        agent.active_revision_id = rev.id
    session.commit()
    return agent


def runtime(session_factory, gateway: FakeGateway, *, hub: EventHub | None = None, **kw) -> HarnessRuntime:
    over = kw.pop("settings", None) or settings()
    return HarnessRuntime(session_factory, hub or EventHub(), over, gateway_transport=gateway.transport, **kw)
