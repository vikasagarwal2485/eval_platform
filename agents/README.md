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
  check runs alongside the evaluator's score. If the verify call returns no text (a thinking model can spend its
  whole output on reasoning), the turn answers with the solve step's working instead of an empty answer.
- **`classifier_router_agent.py`** - a LangGraph multi-agent orchestrator: gets a route for the problem from the
  platform's shared task catalog, then either hands the problem to `reasoning_agent.py` or `chatbot.py` (each its own, separately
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
  `execute_tool <connector>.<tool>` span (tool type `extension`) with `control.connector` and its decision.
- **The agent's own policies** (its governance spec, add-external-agent-policy-specs) are applied by the control plane
  on the same calls, after the org's: `input`/`pre_model` at the gateway, `pre_tool`/`post_tool` on connector calls,
  `input` on routes. A redaction comes back as the `x-eval-policy-redactions` header (or `redactions` in a tool or
  route answer) and is recorded as `harness.policy.redactions` - counts per policy and type, never the text.
- **Test console runs**: the platform spawns the script with `EVAL_TEST_GRANT` in its environment; the SDK sends it
  as `x-eval-test-grant` on gateway, tool, route and ingest calls. Nothing else is needed in an agent's code. A
  router's run also gets one grant per hand-off target kind (`EVAL_REASONING_AGENT_TEST_GRANT`,
  `EVAL_CHATBOT_AGENT_TEST_GRANT`, `EVAL_QA_AGENT_TEST_GRANT`, next to that target's token and key). The reference
  router hands each child the grant of its own kind as `EVAL_TEST_GRANT` and never its own, so the child's turn is
  test traffic in the same run; from a terminal, with no grants, nothing changes.
- **Spans follow the OpenTelemetry GenAI conventions**, the same as a hosted turn's: an `invoke_agent <agent>` root
  (`invoke_workflow <agent>` when the client is given a `workflow_name`), `chat <model>` per model call with
  `gen_ai.provider.name`, and `execute_tool <tool>` per tool call. `Turn.tool_call()` takes `tool_type` (`function`,
  `extension` or `datastore`), `transfer_target` (for a hand-off: the target agent's name, recorded as
  `gen_ai.transfer.target.name`), `data_source` and `error_type`. See [harness/README.md](../harness/README.md#traces).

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
driven as a single one-shot invocation - the same mechanism the platform's Test console (Playground enabled under Settings)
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

`classifier_router_agent.py` (`openspec/changes/add-classifier-router-agent`) is a LangGraph agent that hands work
off to a *second*, independently registered agent - not just a single agent making several calls of its own.

Per turn:
1. **Route** - the router asks the platform for a route (`client.route()`, `POST /api/control/v1/route`). The
   platform classifies the request with the router's registered classifier and makes the routing call on its behalf,
   under the control plane, by the **shared task catalog** (`harness/catalog/tasks.yaml`, stored on the platform as
   catalog `tasks`) - the same guards, intents and difficulty bands the hosted catalog routers use. The decision names
   the action, the hand-off kind and the request's data classification; the router's own code never branches on the
   classifier's raw labels, and it makes no model call of its own (so it needs no gateway key).
2. **Act** - either **hand off** to `reasoning_agent.py` or to `chatbot.py`, depending on the decision's
   `target_kind`, spawned as its own subprocess with its own platform credentials (it registers its own, separate
   turn, under its own agent identity) together with the router's data classification and the route id, or
   **short-circuit**: finish the turn immediately with the decision's fixed response (the catalog's `spam` guard). A
   request the catalog has no route for ends the turn in a visible error rather than a guess - so does a decision
   wanting a hand-off kind this run was never given credentials for.

The router's turn records `execute_tool route` and `execute_tool short_circuit` or `execute_tool
handoff_to_<kind>_agent`. The hand-off span names the target in `gen_ai.transfer.target.name` and lasts until the
target answers. The target runs as its own process, so its spans are in its own trace, under its own agent.

To change how requests are routed, edit the catalog on the Harness page (Catalog) or with
`PUT /api/harness/catalog/tasks`; every save is versioned, audited, and applies to every catalog router's next turn.

### Prerequisites

- The context-classifier service running and reachable (default `http://127.0.0.1:8765`), registered as a
  **`custom`-kind** provider/model on the platform (`make harness-seed` registers it as `classifier_model`).
- This agent registered with a `router` kind, a `routing` declared model (any chat-capable model; the platform makes
  the routing call with it), a `classification` declared model pointing at the custom provider's model above, and one
  or more `handoff_agent_names` naming its own hand-off targets by their registered name:

  ```bash
  curl -s -X POST http://localhost:8000/api/agents \
    -H 'Content-Type: application/json' \
    -d '{"name": "classifier-router-agent", "kind": "router", "declared_models": {"routing": "qwen3:8b", "classification": "@classifier_model/classifier_model"}, "handoff_agent_names": ["reasoning-agent", "chatbot-agent"]}'
  ```

- `reasoning_agent.py` and `chatbot.py` registered too, for the two hand-off branches - note each one's token and
  gateway key (both answer through the gateway).

### Running it

```bash
EVAL_AGENT_TOKEN=<this-agent's-token> \
EVAL_REASONING_AGENT_TOKEN=<reasoning-agent's-token> EVAL_REASONING_AGENT_GATEWAY_KEY=<reasoning-agent's-key> \
EVAL_CHATBOT_AGENT_TOKEN=<chatbot-agent's-token> EVAL_CHATBOT_AGENT_GATEWAY_KEY=<chatbot-agent's-key> \
  agents/.venv/bin/python -m agents.classifier_router_agent --platform-url http://localhost:8000 \
  --problem "The Lakers won their basketball game last night in overtime."
```

`--reasoning-agent-token`/`--reasoning-agent-gateway-key` and `--chatbot-agent-token`/`--chatbot-agent-gateway-key`
are each **optional** - a run that will never route to a given hand-off kind need not supply its credentials - but a
decision that *does* want a kind this run has no credentials for ends that turn in a visible error rather than
silently misrouting or crashing.

The hosted equivalent, `classifier-router-agent-hosted` (`harness/reference/router.yaml`), routes by the same catalog
and hands off to `chatbot-agent-hosted` / `reasoning-agent-hosted` in process. The former `routes.yaml` route map,
its `routing-rules` connector, this script's `--routing rules` mode and hosted classic rules routers are retired:
every router routes by the catalog.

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
