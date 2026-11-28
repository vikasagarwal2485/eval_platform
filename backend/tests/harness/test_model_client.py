"""`add-config-first-agent-harness` task 4.1: the gateway model client."""

from __future__ import annotations

import httpx
import pytest

from app.core.secrets import encrypt
from app.harness.model_client import GatewayError, GatewayModelClient
from tests.harness.fakes import SECRET, FakeGateway, Reply, tool_call


def _client(gw: FakeGateway | None = None, *, transport=None) -> GatewayModelClient:
    return GatewayModelClient(
        "http://gateway.local", encrypt("sk-agent", secret_key=SECRET), secret_key=SECRET,
        transport=transport or gw.transport,
    )


async def test_request_shape_with_fallback_and_forced_tool():
    gw = FakeGateway([Reply("ok", model="ollama_chat/qwen3:8b", thinking="hmm")])
    tools = [{"type": "function", "function": {"name": "resolve_route", "parameters": {}}}]
    choice = {"type": "function", "function": {"name": "resolve_route"}}
    result = await _client(gw).chat("bot__routing", [{"role": "user", "content": "x"}],
                                    fallback_group="bot__routing__fallback", tools=tools, tool_choice=choice)
    assert gw.requests[0] == {
        "model": "bot__routing",
        "messages": [{"role": "user", "content": "x"}],
        "fallbacks": ["bot__routing__fallback"],
        "tools": tools,
        "tool_choice": choice,
    }
    assert gw.auth[0] == "Bearer sk-agent"
    assert (result.content, result.model, result.thinking) == ("ok", "ollama_chat/qwen3:8b", "hmm")
    assert (result.prompt_tokens, result.completion_tokens) == (10, 5)


async def test_no_fallback_field_without_a_fallback():
    gw = FakeGateway([Reply("ok")])
    await _client(gw).chat("g", [])
    assert "fallbacks" not in gw.requests[0]


async def test_missing_model_header_falls_back_to_the_group_name():
    gw = FakeGateway([Reply("ok")])
    assert (await _client(gw).chat("bot__default", [])).model == "bot__default"


async def test_tool_calls_are_parsed_and_unparseable_ones_dropped():
    gw = FakeGateway([Reply("", tool_calls=[tool_call("resolve_route", {"classification": {}}), tool_call("x", "{not json")])])
    result = await _client(gw).chat("g", [])
    assert [(t.name, t.args) for t in result.tool_calls] == [("resolve_route", {"classification": {}})]


async def test_errors_are_mapped_to_clear_messages():
    gw = FakeGateway([Reply(status=401, error="invalid key")])
    with pytest.raises(GatewayError, match=r"rejected the 'g' call \(401\): invalid key"):
        await _client(gw).chat("g", [])

    def boom(request):
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(GatewayError, match="unreachable"):
        await _client(transport=httpx.MockTransport(boom)).chat("g", [])


async def test_an_undecryptable_key_is_a_gateway_error():
    client = GatewayModelClient("http://g", b"garbage", secret_key=SECRET, transport=FakeGateway([]).transport)
    with pytest.raises(GatewayError, match="scoped gateway key"):
        await client.chat("g", [])
