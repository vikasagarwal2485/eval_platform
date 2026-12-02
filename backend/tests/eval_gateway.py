"""A fake LLM gateway for live-evaluation tests (route-live-evaluation-through-gateway): the admin API (groups and
keys, from `test_gateway_sync`'s mock) plus a recording `/chat/completions` that answers judge calls."""

from __future__ import annotations

import dataclasses
import json

import httpx
import pytest

from app.control import evaluator
from app.core import gateway_sync as gs
from tests.test_gateway_sync import GATEWAY_URL, _MockGateway, _patch_gateway

CRITERIA = ("Relevance", "Helpfulness", "Coherence", "Tone and safety")


def judge_json(score: int = 4) -> str:
    return json.dumps({"scores": {n: {"score": score, "reason": "ok"} for n in CRITERIA}})


class EvalGateway:
    def __init__(self, monkeypatch):
        from cryptography.fernet import Fernet

        self.admin = _MockGateway()
        _patch_gateway(monkeypatch, self.admin)
        self.secret = Fernet.generate_key().decode()
        self.chats: list[dict] = []  # {"group", "ref", "body", "headers"}
        self.reply = lambda chat: judge_json()  # -> str content, or an httpx.Response
        self.down = False
        self._refs: dict[str, str] = {}
        evaluator.forget()

    def group_for(self, ref: str) -> str:
        group = gs.evaluator_group_name(ref)
        self._refs[group] = ref
        return group

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("gateway down", request=request)
        body = json.loads(request.content)
        chat = {"group": body["model"], "ref": self._refs.get(body["model"]), "body": body,
                "headers": dict(request.headers)}
        self.chats.append(chat)
        out = self.reply(chat)
        if isinstance(out, httpx.Response):
            return out
        return httpx.Response(200, headers={"x-litellm-model-name": f"ollama_chat/{chat['ref'] or 'judge'}"},
                              json={"model": body["model"], "usage": {"prompt_tokens": 50, "completion_tokens": 20},
                                    "choices": [{"message": {"content": out}}]})

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def settings(self, base):
        return dataclasses.replace(base, gateway_url=GATEWAY_URL, playground_secret_key=self.secret)

    def worker_kwargs(self, base) -> dict:
        return {"settings": self.settings(base), "gateway_transport": self.transport}

    def refs_called(self) -> list[str]:
        return [c["ref"] for c in self.chats]


@pytest.fixture
def eval_gateway(monkeypatch):
    eg = EvalGateway(monkeypatch)
    real_name = gs.evaluator_group_name
    monkeypatch.setattr(gs, "evaluator_group_name", lambda ref: (eg._refs.__setitem__(real_name(ref), ref),
                                                                 real_name(ref))[1])
    yield eg
    evaluator.forget()
