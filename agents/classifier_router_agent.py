"""Reference router agent (`add-classifier-router-agent`, spec `reference-agents`), routing by the platform's shared
task catalog (add-shared-control-plane D8).

Per turn: (1) **route** - the router asks the platform for a route (`client.route()`, `POST /api/control/v1/route`).
The platform classifies the request and makes the routing call on the router's behalf, under the control plane, with
the same catalog, guards, intents and kind binding the hosted catalog routers use; the decision names the action, the
hand-off kind and the request's data classification. (2) **act** - either finish the turn with the decision's fixed
response (`short_circuit`), or hand the problem off (`handoff`) to `reasoning_agent.py` or `chatbot.py` (a `chatbot` or `qa` target), each spawned
as its own subprocess under its own agent identity, with the router's data classification and the route id, so the
child is classified at least as strictly. A request the catalog has no route for, or a decision that wants a kind this
run has no credentials for, ends the turn in a visible error rather than a guess.

Built with LangGraph (a small `StateGraph`: route -> a conditional edge to short_circuit/handoff/no_match). The router
makes no model call of its own, so it needs no gateway key; its targets answer through the gateway with their own.

Hand-off targets receive their credentials through the environment (`EVAL_AGENT_TOKEN`, `EVAL_GATEWAY_KEY`), never as
command-line arguments; the router's own and its targets' credentials can come from the environment too
(`EVAL_AGENT_TOKEN`, `EVAL_REASONING_AGENT_TOKEN`, `EVAL_REASONING_AGENT_GATEWAY_KEY`, `EVAL_CHATBOT_AGENT_TOKEN`,
`EVAL_CHATBOT_AGENT_GATEWAY_KEY`, `EVAL_QA_AGENT_TOKEN`, `EVAL_QA_AGENT_GATEWAY_KEY`). Every target is optional - a run that never needs a given kind need not supply
its credentials. This router's own turn records each step as an `execute_tool` span (`route`, `short_circuit`,
`handoff_to_<target agent name>`, the last naming its target in `gen_ai.transfer.target.name`), never the sub-agent's own LLM
spans (the sub-agent runs as its own process and records its own trace).

Usage:
    EVAL_AGENT_TOKEN=<router-token> \
    EVAL_REASONING_AGENT_TOKEN=<token> EVAL_REASONING_AGENT_GATEWAY_KEY=<key> \
    EVAL_CHATBOT_AGENT_TOKEN=<token> EVAL_CHATBOT_AGENT_GATEWAY_KEY=<key> \
    EVAL_QA_AGENT_TOKEN=<token> EVAL_QA_AGENT_GATEWAY_KEY=<key> \
        python -m classifier_router_agent --platform-url http://localhost:8000 \
        --problem "Apple stock surged today after a strong earnings report."
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypedDict

import httpx
from langgraph.graph import END, StateGraph

sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_agent_sdk import AgentClient, whoami  # noqa: E402

AGENTS_DIR = Path(__file__).resolve().parent



class NoRouteMatched(RuntimeError):
    """The catalog found no route for this request (spec `reference-agents`: "An unmapped classification result does
    not guess a target")."""


# ------------------------------------------------------------------ handoff (reasoning branch)
def _handoff_flags(data_classification: str | None, route_id) -> list[str]:
    flags: list[str] = []
    if data_classification:
        flags += ["--data-classification", data_classification]
    if route_id is not None:
        flags += ["--route-id", str(route_id)]
    return flags


TEST_GRANT_ENV = "EVAL_TEST_GRANT"
# add-external-test-run-ledger (D5): the grant the platform issued for each hand-off target kind of a Test console run
HANDOFF_TEST_GRANT_ENV = {kind: f"EVAL_{kind.upper()}_AGENT_TEST_GRANT" for kind in ("reasoning", "chatbot", "qa")}


def _child_env(token: str, gateway_key: str | None, target_kind: str = "reasoning") -> dict[str, str]:
    """A hand-off child's credentials, through its environment - never on its command line (add-shared-control-
    plane, spec `reference-agents`). Under a Test console run the child gets the grant issued for its own kind and
    never this router's (add-external-test-run-ledger); with none issued it gets no grant, as from a terminal."""
    env = {**os.environ, "EVAL_AGENT_TOKEN": token}
    if gateway_key:
        env["EVAL_GATEWAY_KEY"] = gateway_key
    child_grant = os.environ.get(HANDOFF_TEST_GRANT_ENV.get(target_kind, ""))
    env.pop(TEST_GRANT_ENV, None)
    for var in HANDOFF_TEST_GRANT_ENV.values():
        env.pop(var, None)
    if child_grant:
        env[TEST_GRANT_ENV] = child_grant
    return env


def spawn_reasoning_agent(
    problem: str,
    *,
    platform_url: str,
    reasoning_agent_token: str,
    gateway_url: str,
    reasoning_agent_gateway_key: str,
    otel_endpoint: str | None = None,
    data_classification: str | None = None,
    route_id=None,
    timeout: float = 600.0,
) -> str:
    """Spawns `reasoning_agent.py` as its own subprocess (design.md Decision 8), with its own platform/gateway
    credentials (through its environment) - it registers its own, separate turn under its own agent identity. Its
    `--problem` mode prints exactly the final answer to stdout, so the whole captured, stripped stdout is that
    answer. The router's data classification and route id go with it, so its calls are classified at least as
    strictly."""
    cmd = [sys.executable, "-m", "reasoning_agent", "--platform-url", platform_url, "--gateway-url", gateway_url,
           "--problem", problem, *_handoff_flags(data_classification, route_id)]
    if otel_endpoint:
        cmd += ["--otel-endpoint", otel_endpoint]
    result = subprocess.run(cmd, cwd=str(AGENTS_DIR), capture_output=True, text=True, timeout=timeout,
                            env=_child_env(reasoning_agent_token, reasoning_agent_gateway_key, "reasoning"))
    if result.returncode != 0:
        raise RuntimeError(f"reasoning_agent exited with {result.returncode}: {result.stderr.strip()}")
    return result.stdout.strip()


def spawn_chatbot_agent(
    problem: str,
    *,
    platform_url: str,
    chatbot_agent_token: str,
    gateway_url: str = "http://localhost:4000",
    chatbot_agent_gateway_key: str | None = None,
    otel_endpoint: str | None = None,
    data_classification: str | None = None,
    route_id=None,
    timeout: float = 600.0,
    target_kind: str = "chatbot",
) -> str:
    """Spawns `agents/chatbot.py` as its own subprocess, like `spawn_reasoning_agent()`: its own credentials
    through its environment, its own turn. The chatbot answers through the gateway on its own declared model
    (add-shared-control-plane), so it needs its own gateway key."""
    cmd = [sys.executable, "-m", "chatbot", "--platform-url", platform_url, "--gateway-url", gateway_url,
           "--task", problem, *_handoff_flags(data_classification, route_id)]
    if otel_endpoint:
        cmd += ["--otel-endpoint", otel_endpoint]
    result = subprocess.run(cmd, cwd=str(AGENTS_DIR), capture_output=True, text=True, timeout=timeout,
                            env=_child_env(chatbot_agent_token, chatbot_agent_gateway_key, target_kind))
    if result.returncode != 0:
        raise RuntimeError(f"chatbot exited with {result.returncode}: {result.stderr.strip()}")
    return result.stdout.strip()


# ------------------------------------------------------------------ the graph
class RouterState(TypedDict, total=False):
    turn: Any  # eval_agent_sdk.Turn - spans are recorded directly from inside each node
    problem: str
    platform_url: str
    reasoning_agent_token: str | None
    gateway_url: str
    reasoning_agent_gateway_key: str | None
    chatbot_agent_token: str | None  # add-chatbot-handoff
    chatbot_agent_gateway_key: str | None  # add-shared-control-plane: the chatbot answers through the gateway
    qa_agent_token: str | None  # a `qa` target: the chatbot script, registered as kind qa (support / knowledge base)
    qa_agent_gateway_key: str | None
    client: Any  # the router's AgentClient: the platform resolves its route
    handoff_otel_endpoint: str | None  # forwarded as-is to whichever hand-off subprocess is spawned
    classification: dict
    decision: dict
    final_answer: str


def _catalog_route_node(state: RouterState) -> dict:
    """add-shared-control-plane (D8): the platform resolves the route from the shared task catalog."""
    t = state["turn"]
    decision = state["client"].route(state["problem"], turn=t)
    from eval_agent_sdk.tracing import redactions_header

    t.tool_call(name="route", args={"text": state["problem"]}, result=json.dumps(decision), tool_type="extension",
                description="The shared task catalog's route for this problem, decided by the platform",
                control={"x-eval-decision-id": decision.get("route_id"),
                         "x-eval-policy-redactions": redactions_header(decision.get("redactions")),
                         "x-eval-governance-revision": decision.get("governance_revision")})
    if decision.get("action") == "handoff" and not decision.get("target_kind"):
        decision["action"] = "no_match"
    return {"decision": decision, "classification": {"catalog": decision.get("catalog"),
                                                     "intent": decision.get("intent")}}






def _after_route(state: RouterState) -> str:
    action = state["decision"].get("action")
    return action if action in ("short_circuit", "handoff") else "no_match"


def _short_circuit_node(state: RouterState) -> dict:
    final = state["decision"].get("response", "")
    state["turn"].tool_call(
        name="short_circuit", args=state["decision"], result=final,
        description="Answers directly from the routing decision, without handing off to another agent",
    )
    return {"final_answer": final}


def _missing_handoff_credentials_error(target_kind: str) -> RuntimeError:
    flag = {"reasoning": "--reasoning-agent-token/--reasoning-agent-gateway-key",
            "qa": "--qa-agent-token/--qa-agent-gateway-key"}.get(target_kind, "--chatbot-agent-token")
    return RuntimeError(
        f"the routing decision wants a '{target_kind}' hand-off target, but {flag} "
        f"was not given to this run"
    )


def _handoff_node(state: RouterState) -> dict:
    decision = state["decision"]
    # `target_kind` picks which kind of hand-off target this decision wants (the catalog always names one)
    target_kind = decision.get("target_kind", "reasoning")
    if target_kind == "reasoning":
        token, gateway_key = state.get("reasoning_agent_token"), state.get("reasoning_agent_gateway_key")
        if not token or not gateway_key:
            raise _missing_handoff_credentials_error(target_kind)
    elif target_kind in ("chatbot", "qa"):
        token, gateway_key = state.get(f"{target_kind}_agent_token"), state.get(f"{target_kind}_agent_gateway_key")
        if not token:
            raise _missing_handoff_credentials_error(target_kind)
    else:
        raise ValueError(f"routing decision named an unsupported hand-off target_kind: {target_kind!r}")

    # The agent this kind's token belongs to could be registered under any name (e.g. "discovery-agent"), so it is
    # discovered here with the same best-effort `whoami()` this agent uses for its own identity, using the *target's*
    # token - never blocking the handoff on failure, and falling back to the decision's own label.
    target_agent_name = _discover_agent_name(state["platform_url"], token)
    span_args = {**decision, "target_agent": target_agent_name or decision.get("target_agent")}
    turn = state["turn"]
    handoff = {"data_classification": getattr(turn, "data_classification", None),
               "route_id": getattr(turn, "route_id", None)}
    target_name = target_agent_name or decision.get("target_agent") or f"{target_kind}_agent"
    name = f"handoff_to_{target_name}"  # the agent's registered name, as the hosted router names its span
    description = f"Spawns the reference {target_kind} agent as a subprocess and returns its final answer"
    # GenAI semconv: a tool call that transfers work to another agent names it in `gen_ai.transfer.target.name`;
    # `gen_ai.agent.name` on the span stays this router (the caller)
    span = {"name": name, "args": span_args, "description": description, "tool_type": "extension",
            "transfer_target": target_name,
            "started_at": datetime.now(UTC).isoformat()}
    try:
        if target_kind == "reasoning":
            final = spawn_reasoning_agent(
                state["problem"],
                platform_url=state["platform_url"],
                reasoning_agent_token=token,
                gateway_url=state["gateway_url"],
                reasoning_agent_gateway_key=gateway_key,
                otel_endpoint=state.get("handoff_otel_endpoint"),
                **handoff,
            )
        else:
            final = spawn_chatbot_agent(
                state["problem"],
                platform_url=state["platform_url"],
                chatbot_agent_token=token,
                gateway_url=state["gateway_url"],
                chatbot_agent_gateway_key=gateway_key,
                otel_endpoint=state.get("handoff_otel_endpoint"),
                target_kind=target_kind,
                **handoff,
            )
    except Exception as exc:
        state["turn"].tool_call(**span, error=str(exc), error_type=type(exc).__name__)
        raise
    state["turn"].tool_call(**span, result=final)
    return {"final_answer": final}


def _no_match_node(state: RouterState) -> dict:
    raise NoRouteMatched(f"no route matched for classification result: {state['classification']!r}")


def build_graph():
    """route (the platform resolves it from the shared task catalog) -> short_circuit | handoff | no_match."""
    g = StateGraph(RouterState)
    g.add_node("route", _catalog_route_node)
    g.set_entry_point("route")
    g.add_node("short_circuit", _short_circuit_node)
    g.add_node("handoff", _handoff_node)
    g.add_node("no_match", _no_match_node)
    g.add_conditional_edges(
        "route", _after_route, {"short_circuit": "short_circuit", "handoff": "handoff", "no_match": "no_match",}
    )
    g.add_edge("short_circuit", END)
    g.add_edge("handoff", END)
    g.add_edge("no_match", END)
    return g.compile()


# ------------------------------------------------------------------ one turn
def solve_one(
    client: AgentClient,
    session_id: str,
    gateway_url: str,
    problem: str,
    *,
    platform_url: str,
    reasoning_agent_token: str | None = None,
    reasoning_agent_gateway_key: str | None = None,
    chatbot_agent_token: str | None = None,
    chatbot_agent_gateway_key: str | None = None,
    qa_agent_token: str | None = None,
    qa_agent_gateway_key: str | None = None,
    handoff_otel_endpoint: str | None = None,
    reference: str | None = None,
    system_prompt: str | None = None,
) -> str:
    graph = build_graph()
    with client.turn(session_id, input=problem, reference=reference, system_prompt=system_prompt) as t:
        result = graph.invoke(
            {
                "turn": t,
                "problem": problem,
                "client": client,
                "platform_url": platform_url,
                "reasoning_agent_token": reasoning_agent_token,
                "gateway_url": gateway_url,
                "reasoning_agent_gateway_key": reasoning_agent_gateway_key,
                "chatbot_agent_token": chatbot_agent_token,
                "chatbot_agent_gateway_key": chatbot_agent_gateway_key,
                "qa_agent_token": qa_agent_token,
                "qa_agent_gateway_key": qa_agent_gateway_key,
                "handoff_otel_endpoint": handoff_otel_endpoint,
            }
        )
        final = result["final_answer"]
        t.finish(final)
    return final


# ------------------------------------------------------------------ CLI
def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Reference classifier-routed multi-agent orchestrator")
    env = os.environ.get
    p.add_argument("--platform-url", required=True)
    p.add_argument("--token", default=env("EVAL_AGENT_TOKEN"), help="This agent's ingest token "
                   "(default: $EVAL_AGENT_TOKEN)")
    p.add_argument("--gateway-url", default=env("EVAL_GATEWAY_URL", "http://localhost:4000"),
                   help="The gateway the hand-off targets answer through.")
    p.add_argument(
        "--reasoning-agent-token",
        default=env("EVAL_REASONING_AGENT_TOKEN"),
        help="The reasoning hand-off target's own ingest token. Required only if a route can resolve to "
        "target_kind 'reasoning' - omitting it ends such a turn in a visible error rather than silently failing "
        "the handoff.",
    )
    p.add_argument(
        "--reasoning-agent-gateway-key",
        default=env("EVAL_REASONING_AGENT_GATEWAY_KEY"),
        help="The reasoning hand-off target's own gateway virtual key. See --reasoning-agent-token.",
    )
    p.add_argument(
        "--chatbot-agent-token",
        default=env("EVAL_CHATBOT_AGENT_TOKEN"),
        help="The chatbot hand-off target's own ingest token (add-chatbot-handoff). Required only if a "
        "routing decision can resolve to target_kind 'chatbot' - omitting it ends such a turn in a "
        "visible error rather than silently failing the handoff.",
    )
    p.add_argument(
        "--chatbot-agent-gateway-key",
        default=env("EVAL_CHATBOT_AGENT_GATEWAY_KEY"),
        help="The chatbot hand-off target's own gateway virtual key: it answers through the gateway "
        "(add-shared-control-plane).",
    )
    p.add_argument(
        "--qa-agent-token",
        default=env("EVAL_QA_AGENT_TOKEN"),
        help="The qa hand-off target's own ingest token: an agent of kind qa running the chatbot script, for support "
        "and knowledge-base questions. Required only if a route can resolve to target_kind 'qa'.",
    )
    p.add_argument(
        "--qa-agent-gateway-key",
        default=env("EVAL_QA_AGENT_GATEWAY_KEY"),
        help="The qa hand-off target's own gateway virtual key. See --qa-agent-token.",
    )
    # add-otel-tracing: unset (the default, or EVAL_OTEL_ENDPOINT also unset) is a graceful no-op.
    # Also forwarded to the spawned reasoning-agent subprocess on a handoff, so both agents' spans
    # land under their own separate traces in the same Collector/Tempo - point it at e.g.
    # http://localhost:4317. Falls back to EVAL_OTEL_ENDPOINT - the same env var the platform
    # backend itself reads - so setting it once in a shell configures both without needing this
    # flag repeated (the spawned subprocess also inherits this process's environment, so it would
    # pick up EVAL_OTEL_ENDPOINT on its own too - the explicit forward below still matters when
    # --otel-endpoint was passed as a flag rather than via the environment).
    p.add_argument(
        "--otel-endpoint",
        default=os.environ.get("EVAL_OTEL_ENDPOINT"),
        help="OTLP gRPC endpoint for real tracing, e.g. localhost:4317 (default: $EVAL_OTEL_ENDPOINT)",
    )
    p.add_argument(
        "--system-prompt",
        default=None,
        help="Recorded on the turn (add-agent-playground). The route itself comes from the platform's task "
        "catalog, whose prompts are generated from the catalog. Unset by default.",
    )
    p.add_argument(
        "--skill",
        action="append",
        default=[],
        dest="skills",
        metavar="NAME",
        help="Fetch a named skill's instructions from the platform and prepend them to "
        "--system-prompt (add-agent-playground). Repeatable; applied in the order given.",
    )
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--problem", dest="problem", help="A single problem to answer.")
    g.add_argument(
        "--task", dest="problem",
        help="Alias for --problem (add-agent-playground - a uniform one-shot input flag across every "
        "catalog flavor).",
    )
    return p


def run_once(
    client: AgentClient,
    gateway_url: str,
    problem: str,
    *,
    platform_url: str,
    reasoning_agent_token: str | None = None,
    reasoning_agent_gateway_key: str | None = None,
    chatbot_agent_token: str | None = None,
    chatbot_agent_gateway_key: str | None = None,
    qa_agent_token: str | None = None,
    qa_agent_gateway_key: str | None = None,
    handoff_otel_endpoint: str | None = None,
    system_prompt: str | None = None,
) -> None:
    import uuid

    try:
        final = solve_one(
            client,
            uuid.uuid4().hex,
            gateway_url,
            problem,
            platform_url=platform_url,
            reasoning_agent_token=reasoning_agent_token,
            reasoning_agent_gateway_key=reasoning_agent_gateway_key,
            chatbot_agent_token=chatbot_agent_token,
            chatbot_agent_gateway_key=chatbot_agent_gateway_key,
            qa_agent_token=qa_agent_token,
            qa_agent_gateway_key=qa_agent_gateway_key,
            handoff_otel_endpoint=handoff_otel_endpoint,
            system_prompt=system_prompt,
        )
    except (httpx.HTTPError, NoRouteMatched, RuntimeError) as exc:
        # Covers: the platform's route call failing or refusing, no route matching, and a hand-off subprocess
        # failing - every one fails the turn visibly.
        raise SystemExit(f"error answering this problem: {exc}") from exc
    print(final)


def _discover_agent_name(platform_url: str, token: str) -> str | None:
    """This agent's own registered name (add-otel-tracing: used for `gen_ai.agent.name` on each turn's
    root span), and a hand-off target's real name - a best-effort `whoami()` call that never blocks on failure."""
    try:
        return whoami(platform_url, token).get("name")
    except httpx.HTTPError:
        return None


def _fetch_skill(platform_url: str, token: str, name: str) -> str:
    """One skill's instructions, by name (`add-agent-playground`) - see `chatbot.py`'s identical
    helper; duplicated rather than shared, matching this module's existing `_discover_agent_name()`
    duplication convention."""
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


def compose_system_prompt(base_prompt: str | None, skill_instructions: list[str]) -> str | None:
    """Prepends each skill's instructions, in the order given, ahead of `base_prompt` - see
    `chatbot.py`'s identical helper. Returns `None` when there is neither a base prompt nor any skill."""
    parts = [*skill_instructions, base_prompt] if base_prompt else list(skill_instructions)
    parts = [p for p in parts if p]
    return "\n\n".join(parts) if parts else None


def main(argv: list[str] | None = None) -> None:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if not args.token:
        parser.error("an ingest token (--token or $EVAL_AGENT_TOKEN) is required")
    skill_instructions = [_fetch_skill(args.platform_url, args.token, name) for name in args.skills]
    system_prompt = compose_system_prompt(args.system_prompt, skill_instructions)
    client = AgentClient(
        args.platform_url,
        args.token,
        otel_endpoint=args.otel_endpoint,
        service_name="classifier-router-agent",
        agent_name=_discover_agent_name(args.platform_url, args.token),
        # A real LangGraph `StateGraph` (route -> short_circuit/handoff) run for every turn.
        workflow_name="classifier-router-graph",
    )
    try:
        run_once(
            client,
            args.gateway_url,
            args.problem,
            platform_url=args.platform_url,
            reasoning_agent_token=args.reasoning_agent_token,
            reasoning_agent_gateway_key=args.reasoning_agent_gateway_key,
            chatbot_agent_token=args.chatbot_agent_token,
            chatbot_agent_gateway_key=args.chatbot_agent_gateway_key,
            qa_agent_token=args.qa_agent_token,
            qa_agent_gateway_key=args.qa_agent_gateway_key,
            handoff_otel_endpoint=args.otel_endpoint,
            system_prompt=system_prompt,
        )
    finally:
        client.close()


if __name__ == "__main__":
    main()
