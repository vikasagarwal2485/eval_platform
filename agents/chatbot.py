"""Reference chatbot agent (task 7.1, spec `reference-agents`).

A minimal REPL chatbot. Each user message is one turn with exactly one LLM span, streamed into the eval platform
through the agent SDK. It exists to demonstrate and test the ingest-to-evaluation loop end to end - register it as
an agent, point an evaluator at a *different* model, and its turns show up evaluated with no self-judged score
(spec `reference-agents`, scenario "End-to-end demonstration").

add-shared-control-plane: every answer goes through the shared LLM gateway with this agent's own gateway key, on
its own `<agent>__default` model group (discovered from its registration), and is decided by the platform's control
plane - classified, checked against the org's allowed providers, and substituted with the agent's local policy
fallback when the request may not reach the provider. The chatbot never calls a model server directly. A call the
control plane refuses ends the turn in a visible error naming the reason.

Connector tools: the chatbot asks the platform which connector tools it may call (its connector allowlist, e.g.
`kb-search`) and offers them to the model as function tools (`--tools auto`, the default); each call goes through
the platform, is checked by the control plane, and is a span on the turn. A model too small to call tools can use
`--retrieve kb-search.search` instead: the tool is called with the user's message first and its result given to the
model as context (retrieve-then-answer, like the hosted Q&A agent).

Usage:
    EVAL_AGENT_TOKEN=<ingest-token> EVAL_GATEWAY_KEY=<gateway-key> \
        python -m agents.chatbot --platform-url http://localhost:8000 --gateway-url http://localhost:4000
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_agent_sdk import AgentClient, ControlDenied, ControlUnavailable, whoami  # noqa: E402

DEFAULT_SYSTEM_PROMPT = "You are a helpful, concise assistant."
MODEL_KEY = "default"  # the declared model this chatbot answers with
MAX_TOOL_ROUNDS = 3  # model calls that may ask for tools in one turn, before it must answer


class Tools:
    """The connector tools this turn may use: offered to the model as function tools (`offered`), and/or one tool
    called with the user's message before the model answers (`retrieve`)."""

    def __init__(self, client: AgentClient, available: list[dict], *, offer: bool, retrieve: str | None = None):
        self.client = client
        self.by_name = {_function_name(t): t for t in available} if offer else {}
        self.retrieve = _find(available, retrieve) if retrieve else None

    @property
    def offered(self) -> list[dict]:
        return [{"type": "function", "function": {"name": name, "description": t["description"],
                                                  "parameters": t["input_schema"]}}
                for name, t in self.by_name.items()]

    def call(self, t: dict, arguments: dict, turn) -> str:
        """One connector call through the platform, recorded on the turn. A refusal is returned to the model as
        the tool's result (and recorded as an error), so it can answer without it."""
        try:
            return self.client.tool(t["connector"], t["tool"], arguments, turn=turn)
        except ControlDenied as exc:
            return f"[tool refused by the control plane ({exc.code}): {exc.reason}]"


def _function_name(t: dict) -> str:
    # function names must match ^[a-zA-Z0-9_-]+$; `__` separates the connector from its tool
    return f"{t['connector']}__{t['tool']}".replace("-", "_").replace(".", "_")


def _find(available: list[dict], ref: str) -> dict:
    connector, _, tool = ref.partition(".")
    for t in available:
        if t["connector"] == connector and t["tool"] == tool:
            return t
    names = ", ".join(f"{t['connector']}.{t['tool']}" for t in available) or "none"
    raise SystemExit(f"--retrieve {ref}: not a connector tool this agent may call (allowed: {names})")


def _query_arguments(t: dict, text: str) -> dict:
    """The arguments that pass `text` to a retrieval tool: its `query` parameter, else its first required (or
    first) string parameter."""
    props = (t.get("input_schema") or {}).get("properties") or {}
    if "query" in props or not props:
        return {"query": text}
    strings = [k for k, v in props.items() if (v or {}).get("type") == "string"]
    required = [k for k in (t["input_schema"].get("required") or []) if k in strings]
    return {(required or strings or list(props))[0]: text}


def answer(
    client: AgentClient, models, session_id: str, system_prompt: str, history: list[dict], user_message: str, *,
    data_classification: str | None = None, route_id: str | None = None, tools: Tools | None = None,
) -> str:
    """One turn: a governed model call, plus any connector tool calls (`tools`). `data_classification` /
    `route_id` are what a router handed this conversation off with - sent with every call so the control plane
    classifies it at least as strictly."""
    messages = ([{"role": "system", "content": system_prompt}] if system_prompt else []) + history
    with client.turn(session_id, input=user_message, system_prompt=system_prompt or None) as t:
        t.data_classification, t.route_id = data_classification, route_id
        user_content = user_message
        if tools is not None and tools.retrieve is not None:
            context = tools.call(tools.retrieve, _query_arguments(tools.retrieve, user_message), t)
            user_content = f"Context:\n{context}\n\nQuestion: {user_message}\n\nAnswer using the context above."
        messages.append({"role": "user", "content": user_content})
        offered = tools.offered if tools is not None else []
        for _ in range(MAX_TOOL_ROUNDS):
            result = models.chat(MODEL_KEY, messages, turn=t, **({"tools": offered} if offered else {}))
            if not (offered and result.tool_calls):
                break
            messages.append({"role": "assistant", "content": result.content or "", "tool_calls": result.tool_calls})
            for call in result.tool_calls:
                fn = call.get("function") or {}
                spec = tools.by_name.get(fn.get("name"))
                try:
                    arguments = json.loads(fn.get("arguments") or "{}")
                except ValueError:
                    arguments = {}
                content = (tools.call(spec, arguments, t) if spec is not None
                           else f"[unknown tool '{fn.get('name')}']")
                messages.append({"role": "tool", "tool_call_id": call.get("id"), "content": content})
        else:
            result = models.chat(MODEL_KEY, messages, turn=t)  # out of tool rounds: answer with what it has
        t.finish(result.content)
    return result.content


def _fetch_skill(platform_url: str, token: str, name: str) -> str:
    """One skill's instructions, by name (`add-agent-playground`) - used to compose `--skill` flags
    into the system prompt. Raises `SystemExit` with a clear message on failure (unknown skill or
    platform unreachable), the same visible-failure convention `answer()` already uses for a bad
    LLM call."""
    try:
        resp = httpx.get(
            f"{platform_url.rstrip('/')}/api/ingest/v1/skills/{name}",
            headers={"Authorization": f"Bearer {token}"},
            timeout=30.0,
        )
        resp.raise_for_status()
    except httpx.HTTPStatusError as exc:
        raise SystemExit(f"could not fetch skill '{name}': {exc.response.status_code} {exc.response.text}") from exc
    except httpx.HTTPError as exc:
        raise SystemExit(f"could not fetch skill '{name}': {exc}") from exc
    return resp.json()["instructions"]


def compose_system_prompt(base_prompt: str, skill_instructions: list[str]) -> str:
    """Prepends each skill's instructions, in the order given, ahead of `base_prompt` (spec
    `reference-agents`: "Attached skills are prepended to the system prompt"). Returns
    `base_prompt` unchanged when no skills are attached."""
    parts = [*skill_instructions, base_prompt] if base_prompt else list(skill_instructions)
    return "\n\n".join(p for p in parts if p)


def run_task(client: AgentClient, models, system_prompt: str, task: str, **handoff) -> str:
    """Answers one message and returns the output, instead of starting the interactive REPL
    (`add-agent-playground`: a one-shot invocation, e.g. from the platform's Agent Playground or a router's
    hand-off)."""
    session_id = uuid.uuid4().hex
    return answer(client, models, session_id, system_prompt, [], task, **handoff)


def run_repl(client: AgentClient, models, system_prompt: str, tools: Tools | None = None) -> None:
    session_id = uuid.uuid4().hex
    history: list[dict] = []
    print(f"Chatbot ready (model group={models.groups.get(MODEL_KEY)}). Type 'quit' to exit.")
    while True:
        try:
            user_message = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not user_message or user_message.lower() in ("quit", "exit"):
            break
        try:
            content = answer(client, models, session_id, system_prompt, history, user_message, tools=tools)
        except ControlDenied as exc:
            # The turn is still recorded (as an error, via Turn.__exit__) - the control plane's reason is shown, and
            # nothing is retried against a provider directly.
            print(f"[refused by the control plane ({exc.code}): {exc.reason}]")
            continue
        except (ControlUnavailable, httpx.HTTPError) as exc:
            # The turn is still recorded (as an error, via Turn.__exit__) so it shows up on the platform - only
            # the local REPL loop must survive this and keep taking input, rather than crashing the whole agent.
            print(f"[error calling the gateway: {exc}]")
            continue
        history += [{"role": "user", "content": user_message}, {"role": "assistant", "content": content}]
        print(f"Bot: {content}")


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Reference chatbot agent for the eval platform")
    p.add_argument("--platform-url", required=True, help="Base URL of the eval platform")
    # add-shared-control-plane: credentials come from the environment by default, so a spawning process never has
    # to put them on a command line (a flag still works for a terminal run).
    p.add_argument("--token", default=os.environ.get("EVAL_AGENT_TOKEN"),
                   help="This agent's ingest token (default: $EVAL_AGENT_TOKEN)")
    p.add_argument("--gateway-url", default=os.environ.get("EVAL_GATEWAY_URL", "http://localhost:4000"),
                   help="The shared LLM gateway (default: $EVAL_GATEWAY_URL or http://localhost:4000)")
    p.add_argument("--gateway-key", default=os.environ.get("EVAL_GATEWAY_KEY"),
                   help="This agent's gateway virtual key (default: $EVAL_GATEWAY_KEY)")
    p.add_argument("--data-classification", default=None,
                   choices=["public", "internal", "confidential", "restricted"],
                   help="The classification a router handed this request off with (it can only raise the level)")
    p.add_argument("--route-id", default=None, help="The control-plane route decision behind a hand-off")
    p.add_argument("--system-prompt", default=DEFAULT_SYSTEM_PROMPT)
    p.add_argument("--tools", choices=["auto", "off"], default="auto",
                   help="auto (default): offer the model the connector tools this agent may call (its connector "
                        "allowlist); off: never offer them")
    p.add_argument("--retrieve", default=None, metavar="CONNECTOR.TOOL",
                   help="Call this connector tool with the user's message before answering and give the model its "
                        "result as context, e.g. kb-search.search (for a model too small to call tools)")
    p.add_argument(
        "--skill",
        action="append",
        default=[],
        dest="skills",
        metavar="NAME",
        help="Fetch a named skill's instructions from the platform and prepend them to the system "
        "prompt (add-agent-playground). Repeatable; applied in the order given.",
    )
    p.add_argument(
        "--task",
        default=None,
        help="Answer this one message and exit, instead of starting the interactive REPL "
        "(add-agent-playground).",
    )
    # add-otel-tracing: unset (the default, or EVAL_OTEL_ENDPOINT also unset) is a graceful no-op -
    # this agent's turns are still fully evaluated, just with no span tree to view. Point it at the
    # observability stack's Collector (e.g. http://localhost:4317) to see this agent's calls in
    # Tempo/Grafana. Falls back to EVAL_OTEL_ENDPOINT - the same env var the platform backend itself
    # reads - so setting it once in a shell configures both without needing this flag repeated.
    p.add_argument(
        "--otel-endpoint",
        default=os.environ.get("EVAL_OTEL_ENDPOINT"),
        help="OTLP gRPC endpoint for real tracing, e.g. localhost:4317 (default: $EVAL_OTEL_ENDPOINT)",
    )
    return p


def _discover_agent_name(platform_url: str, token: str) -> str | None:
    """This agent's own registered name (add-otel-tracing: used for `gen_ai.agent.name` on each turn's
    root span), via the same `whoami()` endpoint discovery already uses elsewhere. Best-effort: a
    failure here never blocks startup, and the agent just has no `gen_ai.agent.name` for this run."""
    try:
        return whoami(platform_url, token).get("name")
    except httpx.HTTPError:
        return None


def _discover_tools(client: AgentClient, *, offer: bool, retrieve: str | None) -> Tools | None:
    """The connector tools this agent may call, from the platform. None when there are none to use; a platform
    that does not answer leaves the chatbot without tools (with a warning) unless `--retrieve` needs one."""
    if not offer and not retrieve:
        return None
    try:
        available = client.connector_tools()
    except httpx.HTTPError as exc:
        if retrieve:
            raise SystemExit(f"--retrieve {retrieve}: could not list this agent's connector tools: {exc}") from exc
        print(f"[warning: could not list connector tools, answering without them: {exc}]", file=sys.stderr)
        return None
    if not available and not retrieve:
        return None
    return Tools(client, available, offer=offer, retrieve=retrieve)


def main(argv: list[str] | None = None) -> None:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if not args.token or not args.gateway_key:
        parser.error("an ingest token (--token or $EVAL_AGENT_TOKEN) and a gateway key (--gateway-key or "
                     "$EVAL_GATEWAY_KEY) are required: the chatbot answers only through the gateway")
    skill_instructions = [_fetch_skill(args.platform_url, args.token, name) for name in args.skills]
    system_prompt = compose_system_prompt(args.system_prompt, skill_instructions)
    client = AgentClient(
        args.platform_url,
        args.token,
        otel_endpoint=args.otel_endpoint,
        service_name="chatbot",
        agent_name=_discover_agent_name(args.platform_url, args.token),
    )
    models = client.models(args.gateway_url, args.gateway_key)
    tools = _discover_tools(client, offer=args.tools == "auto", retrieve=args.retrieve)
    try:
        if args.task:
            print(run_task(client, models, system_prompt, args.task, data_classification=args.data_classification,
                           route_id=args.route_id, tools=tools))
        else:
            run_repl(client, models, system_prompt, tools)
    finally:
        models.close()
        client.close()


if __name__ == "__main__":
    main()
