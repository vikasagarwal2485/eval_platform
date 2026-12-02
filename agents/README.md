# Reference agents

Small, runnable agents that demonstrate the live-agent-evaluation loop end to end: they run outside the eval
platform, stream every interaction into it over the [agent SDK](eval_agent_sdk/__init__.py), and get evaluated by
a model that never produced their answers.

- **`chatbot.py`** - a REPL chatbot answering through the shared gateway on its own `default` model group. Each
  exchange is one turn with one LLM span, plus one span per connector tool call. The chatbot offers the model the
  connector tools its registration allows (its connector allowlist, e.g. `kb-search`) as function tools, and calls
  each through the platform (`--tools off` disables this). A model too small to call tools (e.g.
  `qwen2.5:0.5b`) can use `--retrieve kb-search.search` instead: the tool is called with the user's message first
  and its result given to the model as context.
- **`reasoning_agent.py`** - answers a problem through four LLM calls per turn (classify, plan, solve, verify), so
  one turn has multiple spans, potentially from different models. `--suite` replays a suite file's reasoning
  cases and sends each one's expected answer as the turn's reference, so the platform's deterministic correctness
  check runs alongside the evaluator's score.
- **`classifier_router_agent.py`** - a LangChain/LangGraph multi-agent orchestrator: gets a route for the problem
  from the platform's shared task catalog (or, with `--routing rules`, classifies it and makes one gateway-routed
  routing call), then either hands the problem to `reasoning_agent.py` or `chatbot.py` (each its own, separately
  registered agent) or finishes the turn immediately with a canned response. See *Classifier-routed multi-agent
  orchestrator* below.

## Under the shared control plane

Every model call these agents make goes through the shared gateway with the agent's own virtual key, where the
platform's control plane decides it: the request is classified (the agent's registered level, any level a router
handed it, and the org's `classify_as` policies), checked against the org baseline's allowed providers, and
substituted with the agent's local policy fallback, redacted or refused. None of them calls a model server
directly. A refused call ends the turn in a visible error naming the reason (`ControlDenied` in the SDK).

- **Credentials come from the environment**: `EVAL_AGENT_TOKEN` (ingest token) and `EVAL_GATEWAY_KEY` (gateway
  virtual key); the `--token` / `--gateway-key` flags still work for a terminal run. A router's hand-off targets'
  are `EVAL_REASONING_AGENT_TOKEN` / `EVAL_REASONING_AGENT_GATEWAY_KEY` and `EVAL_CHATBOT_AGENT_TOKEN` /
  `EVAL_CHATBOT_AGENT_GATEWAY_KEY`, and the router hands them to its children the same way - never on a command line.
- **Your own agents** get the same governance from the SDK: `client.models(gateway_url, gateway_key)` returns an
  OpenAI-compatible client for the agent's own model groups that sends the control headers and records each call;
  `control_headers(turn)` gives the headers to any other client (e.g. `ChatOpenAI(default_headers=...)`);
  `client.route(text, turn=t)` and `client.tool(connector, tool, args, turn=t)` use the platform's shared task
  catalog and registered connectors; `client.connector_tools()` lists the tools the agent may call, with input
  schemas. Each governed call's span records the control plane's decision from the gateway's `x-eval-*` response
  headers: `control.decision`, `control.decision_id`, `control.mode`, and the same
  `harness.data_classification` / `harness.data_classification.reasons` /
  `harness.data_classification.pii_types` (for example `person`, never the name itself) / `harness.model.substituted_from`
  attributes a hosted trace has (the turn's strictest level also goes on its root span). A connector call is an
  `execute_tool` span named `<connector>.<tool>` with `control.connector` and its decision.

```python
from eval_agent_sdk import AgentClient, ControlDenied

client = AgentClient("http://localhost:8000", token)
models = client.models("http://localhost:4000", gateway_key)
with client.turn("session-1", input="What is the capital of Finland?") as t:
    try:
        reply = models.chat("default", [{"role": "user", "content": "What is the capital of Finland?"}], turn=t)
        t.finish(reply.content)
    except ControlDenied as exc:  # e.g. provider_not_allowed for a confidential request with no local fallback
        t.finish(f"refused: {exc.reason}")
```

`chatbot.py` needs only `httpx` (see [`eval_agent_sdk`](eval_agent_sdk/__init__.py)) - no platform backend
dependency - and the gateway. `reasoning_agent.py` also needs `litellm` (its LLM calls go through the shared gateway - see
*Task-routed calls* below) and, for `--suite <file>.yaml`, `pyyaml` (a `.json` suite needs nothing extra).
`classifier_router_agent.py` additionally needs `langchain`, `langchain-openai`, `langgraph` and `mcp`. See
[`requirements.txt`](requirements.txt).

### Task-routed calls (`reasoning_agent.py`)

By default, `reasoning_agent.py`'s plan and verify calls route through the shared LLM gateway
([`gateway/`](../gateway/), `openspec/changes/add-litellm-gateway-infra`) to this agent's own `reasoning` model
group, and its solve call to its `generation` group - each group can be configured with a different model, so
one turn's three calls aren't necessarily all answered by the same model. This needs the gateway running
(`gateway/README.md`) and a virtual key scoped to those two groups:

```bash
agents/.venv/bin/python -m agents.reasoning_agent --platform-url http://localhost:8000 --token <TOKEN> \
  --gateway-key <virtual-key-from-gateway/README.md> --problem "..."
```
`--gateway-url` defaults to `http://localhost:4000` (the gateway's local dev default) and rarely needs setting.

**The agent discovers its own gateway group names at startup** (`add-agent-self-discovery`): it calls the
platform's `GET /api/ingest/v1/whoami` with its own `--token`, which returns the exact
`<your-agent-slug>__reasoning`/`<your-agent-slug>__generation` group names the platform's own
`declared_models`-synced gateway sync (`add-gateway-model-sync`) already created for this agent - no matter
what you registered it as, with nothing to pass by hand. If the platform is unreachable or the token is
rejected when discovery is attempted, the agent falls back to the hardcoded `reasoning-agent__reasoning`/
`reasoning-agent__generation` defaults and prints a visible warning, rather than failing to start.

**`--reasoning-model-group`/`--generation-model-group` override discovery** for when you want a different group
than the one discovery would find - e.g. pointing a test run at a different agent's groups. Passing either flag
skips discovery entirely for that task and uses exactly what you gave, with no platform round-trip:

```bash
agents/.venv/bin/python -m agents.reasoning_agent --platform-url http://localhost:8000 --token <TOKEN> \
  --gateway-key <virtual-key-scoped-to-the-target-agent's-groups> \
  --reasoning-model-group my-reasoner__reasoning --generation-model-group my-reasoner__generation \
  --problem "..."
```

There is no mode that skips the gateway (the former `--model` local-testing mode was removed by
add-shared-control-plane): for a one-model setup, point the agent's declared models at the same model.

### Verifying self-discovery end to end

A step-by-step check that discovery actually resolves this agent's own gateway groups - useful after touching
anything in `gateway_sync.py`, `app/api/ingest.py`'s `whoami` route, or this agent's discovery logic. Needs the
platform running **with** `EVAL_GATEWAY_URL`/`EVAL_GATEWAY_ADMIN_KEY` set (`gateway/README.md`, "Wiring it into
the backend") and the gateway running with `STORE_MODEL_IN_DB=True`.

1. **Register an agent under any name** (deliberately not `"reasoning-agent"` - the point is that discovery
   works regardless of what it's called):

   ```bash
   curl -s -X POST http://localhost:8000/api/agents \
     -H "Content-Type: application/json" \
     -d '{"name":"discovery-test","kind":"reasoning","declared_models":{"reasoning":"qwen3:8b","generation":"gemma4:e4b"}}' \
     | tee /tmp/agent.json | python3 -m json.tool
   ```
   Save the `"token"` field from the response.

2. **Call `whoami` and confirm the computed group names**:

   ```bash
   TOKEN="<the token from step 1>"
   curl -s http://localhost:8000/api/ingest/v1/whoami -H "Authorization: Bearer $TOKEN" | python3 -m json.tool
   ```
   Expect `"gateway_model_groups": {"reasoning": "discovery-test__reasoning", "generation":
   "discovery-test__generation"}` - the same `<slug>__<task>` names `gateway_sync.py` already used to create
   the real groups (confirm with `GET /model/info` against the gateway, same pattern as `gateway/README.md`).

3. **Mint a virtual key scoped *only* to those two groups** - narrow scoping is the actual test: if discovery
   ever silently fell back to the hardcoded `reasoning-agent__*` defaults, the call below would fail loudly
   (403) instead of quietly succeeding against the wrong thing:

   ```bash
   curl -s http://localhost:4000/key/generate \
     -H "Authorization: Bearer $LITELLM_MASTER_KEY" -H "Content-Type: application/json" \
     -d '{"models": ["discovery-test__reasoning", "discovery-test__generation"], "key_alias": "discovery-test-key"}'
   ```
   If this prints an error object instead of one containing a `"key"` field, `$LITELLM_MASTER_KEY` is unset or
   wrong in your shell - `echo "$LITELLM_MASTER_KEY"` to check before assuming anything else is broken.

4. **Run the agent with no group flags at all**:

   ```bash
   GATEWAY_KEY="<the key from step 3>"
   agents/.venv/bin/python -m agents.reasoning_agent \
     --platform-url http://localhost:8000 --token "$TOKEN" \
     --gateway-url http://localhost:4000 --gateway-key "$GATEWAY_KEY" \
     --problem "what is 6 times 7?"
   ```
   A clean final answer with no errors means discovery worked - the key has no access to the old defaults.

5. **Confirm which models actually answered**, via the platform rather than trusting stdout alone:

   ```bash
   AGENT_ID=$(python3 -c "import json; print(json.load(open('/tmp/agent.json'))['id'])")
   curl -s "http://localhost:8000/api/agents/$AGENT_ID/turns?limit=1" | python3 -c "
   import json, sys
   t = json.load(sys.stdin)[0]
   print('status:', t['status'], '| models:', t['models'])
   "
   ```
   Expect `status: ok` and `models: ['ollama_chat/qwen3:8b', 'ollama_chat/gemma4:e4b']`.

6. **(Optional) Confirm an explicit override still wins**, with no platform round-trip for that task:

   ```bash
   agents/.venv/bin/python -m agents.reasoning_agent \
     --platform-url http://localhost:8000 --token "$TOKEN" \
     --gateway-url http://localhost:4000 --gateway-key "$GATEWAY_KEY" \
     --reasoning-model-group discovery-test__reasoning --generation-model-group discovery-test__generation \
     --problem "what is 1 plus 1?"
   ```

7. **(Optional) Confirm a failed discovery still lets the agent start**, with a visible warning rather than a
   crash - point `--platform-url` at a port nothing is listening on:

   ```bash
   agents/.venv/bin/python -m agents.reasoning_agent \
     --platform-url http://localhost:9999 --token "$TOKEN" \
     --gateway-url http://localhost:4000 --gateway-key "$GATEWAY_KEY" \
     --problem "what is 2 plus 2?" 2>&1 | grep -i warning
   ```
   (The run then fails at the actual gateway call too, since the fallback defaults' groups don't exist for
   this agent - expected. The point of this step is only to see the warning print before that happens.)

8. **Clean up** - delete the test agent, its two gateway groups (`/model/info` -> `/model/delete`, same as
   `gateway/README.md`), and the virtual key:

   ```bash
   curl -s -X DELETE "http://localhost:8000/api/agents/$AGENT_ID"
   curl -s -X POST http://localhost:4000/key/delete \
     -H "Authorization: Bearer $LITELLM_MASTER_KEY" -H "Content-Type: application/json" \
     -d "{\"keys\": [\"$GATEWAY_KEY\"]}"
   ```

## Prompt caching

If your agent makes repeated calls with a long, mostly-stable prompt (a system preamble, a
multi-turn conversation), see [`CACHING.md`](CACHING.md) for the pattern - worked from this
platform's own `apply_skills()` - and the one correctness trap (a full-response cache quietly
faking a timing measurement) to avoid if you're benchmarking your agent's own performance.

## Setup

These agents are meant to run **anywhere** - not necessarily on the same machine or in the same Python
environment as the platform itself - so they get their own small venv, separate from `backend/.venv`:

```bash
make agents-setup   # from the repo root: creates agents/.venv and installs requirements.txt
```

Run either agent from the **repo root** with that venv's interpreter, e.g.
`agents/.venv/bin/python -m agents.chatbot --help`. If you're already inside `backend/.venv` (it depends on
`httpx` and `pyyaml` too), that works as well - a separate venv is a convenience, not a requirement.

## Playground mode (`--system-prompt` / `--skill` / `--task`)

All three scripts (`add-agent-playground`) accept the same three flags, letting any of them be
driven as a single one-shot invocation - the same mechanism the platform's own Agent Playground UI
uses to spawn these scripts directly, and one you can use by hand from a terminal exactly the same
way:

- **`--system-prompt TEXT`** - overrides the script's hardcoded default prompt (`chatbot.py`'s
  single call; `reasoning_agent.py`'s plan/solve/verify calls - its classification call uses no
  free-form prompt, so it is unaffected; `classifier_router_agent.py`'s routing-decision call).
- **`--skill NAME`** (repeatable) - fetches a named skill's instructions from the platform (the
  same stored content a benchmark run would attach - `skills-registry`) and prepends it, in the
  order given, ahead of whichever system prompt is in effect. Needs `--platform-url`/`--token` to
  resolve, like every other platform call these scripts make.
- **`--task TEXT`** - a one-shot input to answer and exit. On `chatbot.py` this replaces the
  default interactive REPL for this one invocation; on `reasoning_agent.py` and
  `classifier_router_agent.py` it is simply an alias for `--problem` (both already answer one
  input and exit - there was no REPL to replace), kept as a separate flag name so a caller (like
  the backend's own spawn code) can use one uniform flag across every catalog flavor.

```bash
# chatbot.py: one message, with two skills attached, instead of the REPL
EVAL_AGENT_TOKEN=<token> EVAL_GATEWAY_KEY=<key> agents/.venv/bin/python -m agents.chatbot \
    --platform-url http://localhost:8000 \
    --system-prompt "You are a terse assistant." --skill step-by-step --skill cite-sources \
    --task "What is the capital of France?"

# chatbot.py: answer from the help-center knowledge base (the agent's connector allowlist must include kb-search)
EVAL_AGENT_TOKEN=<token> EVAL_GATEWAY_KEY=<key> agents/.venv/bin/python -m agents.chatbot \
    --platform-url http://localhost:8000 --otel-endpoint localhost:4317 --retrieve kb-search.search \
    --task "Can you send me instructions to reset the account password on test@abc.com?"

# reasoning_agent.py: --task is an alias for --problem
agents/.venv/bin/python -m agents.reasoning_agent --platform-url http://localhost:8000 --token <token> \
    --gateway-key <key> --system-prompt "Show your work tersely." --skill step-by-step \
    --task "A train travels 60 miles in 40 minutes. What is its speed in mph?"
```

## Classifier-routed multi-agent orchestrator

`classifier_router_agent.py` (`openspec/changes/add-classifier-router-agent`) proves the same gateway-only,
self-discovered, fallback-capable task-routing conventions `reasoning_agent.py` already uses hold for a real
agentic-framework (LangChain/LangGraph) agent that uses actual LLM-driven tool-calling and hands work off to a
*second*, independently registered agent - not just a single agent making several calls of its own.

Per turn:
1. **Classify** - an HTTP call to an external, already-running context-classifier service
   (`https://github.com/vikasagarwal2485/llms/tree/main/classifier_model`'s `POST /classify`) - a `tool` span,
   not an `llm` span. Not a generative model call, so it is explicitly exempt from the gateway-only constraint
   every other call in this repo's agents is held to.
2. **Route** - one gateway-routed LLM call (via `langchain-openai`'s `ChatOpenAI`, addressed to this agent's own
   discovered `routing` task group) that must call the `resolve_route` tool, reached over MCP, to decide what
   happens next. The tool's own result *is* the routing decision - the orchestrator's own code never branches on
   the classifier's raw labels.
3. **Act** - either **hand off** to `reasoning_agent.py` or to `chatbot.py` (`add-chatbot-handoff`), depending on
   the routing decision's `target_kind`, spawned as its own subprocess with its own platform credentials (it
   registers its own, separate turn, under its own agent identity - never attributed to the orchestrator's
   spans), or **short-circuit**: finish the turn immediately with a canned response and no further model call at
   all. An unmapped classification result ends the turn in a visible error rather than guessing a branch - so
   does a routing decision wanting a hand-off kind this run was never given credentials for.

The `resolve_route` tool is served by `harness/connectors/routing_mcp/server.py` (at the repository root), a small
standalone MCP server (stdio transport) this agent spawns from the repository root and owns for the duration of
resolving one turn's routing decision. The hosted router uses the same server as its `routing-rules` connector. Its
label -> action mapping lives in `harness/connectors/routing_mcp/routes.yaml` - edit that file to add, reorder or
change rules; no code change is needed anywhere.

### Prerequisites

- The context-classifier service running and reachable (default `http://127.0.0.1:8765`).
- That service registered as a **`custom`-kind** provider/model on the platform (`add-custom-model-provider-kind`)
  - no key, just a base URL - so this agent can discover its address instead of relying on a hardcoded one:

  ```bash
  curl -s -X POST http://localhost:8000/api/providers \
    -H 'Content-Type: application/json' \
    -d '{"kind": "custom", "name": "context-classifier", "base_url": "http://127.0.0.1:8765"}'
  curl -s -X POST http://localhost:8000/api/providers/<id-from-above>/models \
    -H 'Content-Type: application/json' -d '{"model_id": "classify"}'
  ```

- This agent registered with a `router` kind, a `routing` declared model (any chat-capable model/group), a
  `classification` declared model pointing at the custom provider's model above, and one or more
  `handoff_agent_names` naming its own hand-off targets by their registered name:

  ```bash
  curl -s -X POST http://localhost:8000/api/agents \
    -H 'Content-Type: application/json' \
    -d '{"name": "classifier-router-agent", "kind": "router", "declared_models": {"routing": "qwen3:8b", "classification": "@context-classifier/classify"}, "handoff_agent_names": ["reasoning-agent", "chatbot-agent"]}'
  ```

- `reasoning_agent.py` registered too (however you'd normally run it), for the reasoning hand-off branch - note
  its token and gateway key.
- `chatbot.py` registered too (`add-chatbot-handoff`), for the chatbot hand-off branch - note its token and
  gateway key (it answers through the gateway).
- A virtual gateway key for *this* agent, scoped to its own `routing` group (`gateway/README.md`).

### Running it

```bash
EVAL_AGENT_TOKEN=<this-agent's-token> \
EVAL_REASONING_AGENT_TOKEN=<reasoning-agent's-token> EVAL_REASONING_AGENT_GATEWAY_KEY=<reasoning-agent's-key> \
EVAL_CHATBOT_AGENT_TOKEN=<chatbot-agent's-token> EVAL_CHATBOT_AGENT_GATEWAY_KEY=<chatbot-agent's-key> \
  agents/.venv/bin/python -m agents.classifier_router_agent --platform-url http://localhost:8000 \
  --problem "The Lakers won their basketball game last night in overtime."
```

By default (`--routing catalog`) the platform resolves the route from the **shared task catalog** - the same
catalog hosted catalog routers use - making the classification and routing calls on this router's behalf under
the control plane, and returns the route with the request's data classification. The router passes both the
classification and the route id to the child it hands off to. `--routing rules` keeps the original path below
(classify, one routing call, `routes.yaml`) and then needs this router's own `--gateway-key`; it resolves
`routes.yaml` through the platform's registered `routing-rules` connector rather than a server it starts itself.

Both the routing model group and the classifier's address are discovered from this agent's own registration at
startup (`GET /api/ingest/v1/whoami` - the same mechanism `reasoning_agent.py` uses, extended by
`add-custom-model-provider-kind` to also expose a `custom`-kind dependency's address). Override either
explicitly when needed - e.g. to point a test run at a different agent's group or a different classifier
instance - with no platform round-trip for the one(s) you override:

```bash
agents/.venv/bin/python -m agents.classifier_router_agent --routing rules \
  --platform-url ... --token ... --gateway-url ... --gateway-key ... \
  --routing-model-group my-router__routing --classifier-url http://127.0.0.1:9999 \
  --problem "..."
```

`--routing-fallback-group` names a gateway group to fall back to if the routing call's primary group is
unreachable, the same way `reasoning_agent.py`'s fallback flags work.

`--reasoning-agent-token`/`--reasoning-agent-gateway-key` and `--chatbot-agent-token` (`add-chatbot-handoff`)
are each **optional** - a run that will never route to a given hand-off kind need not supply its credentials -
but a routing decision that *does* want a kind this run has no credentials for ends that turn in a visible
error rather than silently misrouting or crashing. `chatbot.py` itself has no self-discovery of its own model,
so the chatbot branch discovers the target's declared model on its behalf (via `whoami()`, using the target's
own token) and passes it through explicitly.

**Chatbot vs. reasoning is decided by `complexity`, not by news topic**: the classifier only knows spam and
`ag_news` topic, neither of which says how much reasoning a problem needs - topic-only routing sent
"What is the capital of Finland?" (topic `Sci-Tech`/`Business`) to the reasoning agent. So the routing LLM
now sees the problem text and sets a required `complexity` argument (`simple` or `reasoning`) on its
`resolve_route` call; if it omits or garbles it, a deterministic heuristic (`heuristic_complexity()`: math
expressions, reasoning keywords, long or multi-question prompts -> `reasoning`) fills it in. The agent adds
it to the classification as `complexity: {"label": ..., "source": "routing_llm" | "heuristic"}`, and
`routes.yaml` matches `complexity` right after the spam rule: `simple` -> chatbot, `reasoning` -> reasoning.

**A note on the classifier's own labels**: the reference `routes.yaml` routes any confidently
`spam`-labeled result (`min_confidence: 0.8` - see below) to the short-circuit branch, then routes on
`complexity` (above). The `ag_news` topic rules after that are only a fallback for callers that don't supply
`complexity`: `Sports`/`World` go to the chatbot, every other topic (`Business`/`Sci-Tech`) to reasoning -
a demonstration split, not a claim that a topic label reliably predicts how much reasoning a problem needs.
The classifier is also a
real, independently trained model, and its `spam` detector can be noisy in practice - a perfectly ordinary
sentence can land barely above its 0.5 binary decision boundary (e.g. 0.54) even while the *other* loaded
task (`ag_news`) classifies it with real confidence. If you want to see the classifier's raw confidence for
a given sentence first, `curl -s -X POST http://127.0.0.1:8765/classify -d '{"text": "..."}'`.

**`min_confidence` (found via live testing)**: a rule in `routes.yaml` may name a minimum confidence its own
task's result must meet - a label match below it doesn't count, and `resolve_route` keeps checking the
remaining rules, exactly as if that rule weren't there for this result. Found live: a genuine
partial-differential-equation problem was short-circuited as spam on a 0.54 `spam` confidence alone, even
though `ag_news` classified it (as `Sci-Tech`) at 0.79 confidence. The reference `spam` rule's own
`min_confidence: 0.8` is deliberately the highest bar in this file - short-circuiting is the most
consequential action available (the problem is discarded outright, with no model call and no chance to
answer), so it should take the most convincing. A rule with no `min_confidence` (every `ag_news` rule here)
is unaffected, matching on label alone exactly as before this field existed.

## Demonstration setup: agent and evaluator on different models

The point of this capability is that an agent is never evaluated by the model that answered. Use two different
local models, or register an enterprise model as the evaluator via `/api/providers` (see the main README's
*Enterprise model providers* section).

1. **Start the platform** (from the repo root): `make run` (serves on `http://localhost:8000`), with Ollama
   running and at least two models pulled, e.g. `qwen3:8b` (the agent) and `gemma3:4b` (the evaluator).

2. **Register the agent**, declaring the model(s) it uses, and note the ingest token shown once. `declared_models`
   is a map keyed by task type - `chatbot.py` has one undifferentiated task, so it uses the conventional
   `"default"` key; a task-routed `reasoning_agent.py` would declare `{"reasoning": "...", "generation": "..."}`
   instead (see *Task-routed calls* above). A value can be a plain model-reference string, or an object carrying
   generation-parameter overrides - for example `{"model": "qwen3:8b", "params": {"temperature": 0.2}}`:

   ```bash
   curl -s -X POST http://localhost:8000/api/agents \
     -H 'Content-Type: application/json' \
     -d '{"name": "demo-chatbot", "kind": "chatbot", "declared_models": {"default": "qwen3:8b"}}'
   # => {"id": 1, "token": "<TOKEN>", ...}
   ```

   If the gateway is running with `STORE_MODEL_IN_DB=True` and the backend has a gateway admin credential
   configured (`gateway/README.md`), registering or updating `declared_models` also creates or updates the
   matching gateway model group automatically - `gateway/config.yaml` is no longer the only way a per-agent
   group gets configured. The response's `gateway_sync` field reports the outcome per task type; a failure
   there never blocks the registration itself (see `openspec/changes/add-gateway-model-sync`).

3. **Configure a different model as its evaluator** (saving an evaluator matching any declared model is rejected -
   see spec `agent-registry`):

   ```bash
   curl -s -X PATCH http://localhost:8000/api/agents/1 \
     -H 'Content-Type: application/json' \
     -d '{"eval_config": {"evaluators": ["gemma3:4b"], "quiet_period_s": 5}}'
   ```

4. **Run the chatbot** against the platform (from the repo root, using the venv from *Setup* above):

   ```bash
   EVAL_AGENT_TOKEN=<TOKEN> EVAL_GATEWAY_KEY=<VIRTUAL_KEY> \
     agents/.venv/bin/python -m agents.chatbot --platform-url http://localhost:8000
   ```

   Or the reasoning agent, once on a single problem and once replaying a suite's reasoning cases (both through the
   gateway, on its own declared models - see *Task-routed calls* above):

   ```bash
   EVAL_AGENT_TOKEN=<TOKEN> EVAL_GATEWAY_KEY=<VIRTUAL_KEY> agents/.venv/bin/python -m agents.reasoning_agent \
     --platform-url http://localhost:8000 --problem "A train travels 60 miles in 40 minutes. What is its speed in mph?"

   EVAL_AGENT_TOKEN=<TOKEN> EVAL_GATEWAY_KEY=<VIRTUAL_KEY> agents/.venv/bin/python -m agents.reasoning_agent \
     --platform-url http://localhost:8000 --suite backend/app/data/starter_suite.yaml
   ```

5. **Watch it get evaluated.** After the configured quiet period, open the agent in the UI (Agents -> demo-chatbot)
   or poll its turns:

   ```bash
   curl -s http://localhost:8000/api/agents/1/turns | python3 -m json.tool
   ```

   Each turn's evaluation shows a score from `gemma3:4b`, never a self-judged one - `qwen3:8b` (the agent's own
   model) is never eligible to evaluate its own turns, even if it were mistakenly added to the evaluator list
   (that save is rejected up front).

`tests/test_reference_agents.py` and `tests/test_reference_agents_demo.py` in the backend test suite exercise
this same shape - the exact events the agents emit, and the full ingest-to-evaluation path - without needing a
live Ollama or platform process.
