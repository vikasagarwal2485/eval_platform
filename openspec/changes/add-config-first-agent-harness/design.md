# Design

## Context

See proposal.md, "Why". The relevant current state:

- **Three script agents** (`agents/chatbot.py`, `agents/reasoning_agent.py`, `agents/classifier_router_agent.py`)
  each duplicate `_fetch_skill`, `compose_system_prompt` and `_discover_agent_name`, and build their own model
  clients. `chatbot.py` calls Ollama directly. The router calls the classifier over raw HTTP, spawns
  `routing_mcp/server.py` over stdio itself, and hands off by spawning other scripts with tokens on argv.
- **The platform already provides most of the control plane**: identity and ingest tokens (`agent-registry`), a
  LiteLLM gateway with per-`(agent, task)` groups (`agent-llm-gateway`), automatic group sync and scoped
  virtual-key minting (`gateway-model-sync`, `app/core/gateway_sync.py`), encrypted credential storage
  (`app/core/secrets.py`), custom-provider endpoint resolution for the classifier (`whoami`'s
  `custom_model_endpoints`), skills (`skills-registry`), the ingest contract and live evaluation
  (`trace-ingestion`, `live-evaluation`), OTel tracing (`add-otel-tracing`), test suites with deterministic
  reference scoring (`app/core/scoring`), and a benchmark "is measuring" signal (`runner`).
- **What is missing**: an agent definition the platform can execute, a runtime, policies, governed tool access,
  and revision governance. Option B (hosted) and config-first were chosen during exploration: agents are
  configuration, so the platform runs no untrusted code.
- **The hard constraint**: nothing under `agents/` changes, and the hosted equivalents must behave like the
  scripts.

## Goals / Non-Goals

**Goals:**
- One runtime that executes every hosted agent from a validated spec, with policies, budgets and connectors
  enforced at a single chokepoint.
- Behavioural parity with the three script agents, proven by golden tests rather than asserted.
- Reuse the existing gateway, sync, secrets, ingest, evaluation and tracing machinery rather than building
  parallel paths.
- A runtime boundary clean enough to move into a separate worker process later without spec or API changes.

**Non-Goals:**
- **Code agents (framework mode)**: running LangGraph or other user code. That needs sandboxed images and is a
  separate change. The spec's `driver.type` is the extension point.
- **A `tool_loop` driver** (the model chooses tools freely in a loop). Q&A is served by a deterministic
  retrieve-then-answer pipeline. A model-directed loop adds non-determinism and needs human-approval semantics,
  so it waits for a later change.
- **Human-in-the-loop "ask" decisions and durable pause/resume of a turn**: they require checkpointed sessions.
  Policies are `allow`, `deny` or `redact` only.
- **Model-based guardrails** (an LLM judging jailbreaks or groundedness at runtime). All v1 policies are
  deterministic, so their latency is negligible and their results are reproducible.
- **A network tool gateway separate from the runtime.** Because config-only agents run no code, the runtime
  already is the tool chokepoint. A network tool gateway becomes necessary only with framework mode.
- **User authentication and authorization.** The platform has none today. The audit log records the actor from a
  request header (`X-Actor`) or `unknown`.
- **Migrating the playground** to hosted agents. The playground keeps spawning scripts. Hosted agents get their
  own test console.

## Architecture

```
  +--------------------------- backend process ----------------------------------------+
  |                                                                                    |
  |  api/harness.py   (specs, revisions, stage/promote/rollback, invoke, connectors,   |
  |                    org policy, runs, audit, JSON Schema)                           |
  |        |                                                                           |
  |        v                                                                           |
  |  harness/runtime.py --- loads active/staged revision, builds RunContext ------+    |
  |        |                                                                      |    |
  |        v                                                                      |    |
  |  drivers/ {single_shot, pipeline, router}                                     |    |
  |        |  every model call / tool call goes through the RunContext:           |    |
  |        |                                                                      |    |
  |        +--> policy engine (H1..H6, org first, deny-overrides) + budget meter  |    |
  |        +--> model client  --httpx--> LiteLLM gateway (scoped virtual key)     |    |
  |        +--> connector client --MCP--> stdio subprocess / HTTP MCP server      |    |
  |        +--> handoff --> runtime.invoke(target, parent_run) (same process)     |    |
  |        +--> recorder --> ingest.apply_events() (same fn as POST /v1/events)   |    |
  |                       --> OTel spans (same names/attrs as eval_agent_sdk)     |    |
  |                       --> harness_run row (ledger + policy decisions)         |    |
  |                                                                               |    |
  |  gateway_sync.py (existing) <-- promote / stage / rollback -------------------+    |
  +------------------------------------------------------------------------------------+
         |                      |                                  |
         v                      v                                  v
   LiteLLM gateway       MCP connector processes            existing live-eval worker,
   (per-agent groups,    (e.g. agents/routing_mcp,          SSE hub, Tempo
    candidate groups)     harness/connectors/kb_search)
```

Package layout (`backend/app/harness/`): `spec.py` (Pydantic models, which are the source of the JSON Schema),
`validate.py` (platform-state checks), `hashing.py`, `runtime.py`, `context.py` (RunContext: budget meter,
policy engine, clients, recorder), `drivers/{single_shot,pipeline,router}.py`, `model_client.py`,
`connectors.py`, `policies/{engine,builtin}.py`, `recorder.py`, `gate.py`, `history.py`. The repository's
top-level `harness/` holds data only: `reference/*.yaml`, `org-baseline.yaml`, `schema/agent-spec.v1.json`,
and `connectors/kb_search/`.

## Decisions

### D1: The runtime lives inside the backend process, behind a narrow interface
Hosted runs execute as asyncio tasks in the backend. This is safe because config-only agents run no user code:
the only foreign processes are MCP connectors, and those are already separate subprocesses (D8). It also gives
direct access to the DB session, the SSE hub, the secrets module, the gateway settings and the ingest
function, without a new service to deploy.
*Alternatives:* a separate worker process with a queue. That gives better isolation and scaling, but adds a queue,
a deployment and a second DB writer, for no safety gain while agents are config-only. The runtime is written
against `RunContext` plus an `invoke()` entry point, so it can move behind a queue later without touching
drivers or specs.

### D2: Recording goes through the existing ingest function, not HTTP and not direct row writes
The per-event loop in `POST /api/ingest/v1/events` is extracted into `apply_ingest_events(session, hub, agent,
events)`. The HTTP route calls it, and so does the harness recorder, with exactly the same `turn.start` and
`turn.end` dicts `eval_agent_sdk` would send (built by validating against the same `TurnStartEvent` and
`TurnEndEvent` schemas). Sampling, evaluation queueing, SSE events, liveness, truncation and idempotency
therefore behave identically for hosted turns, and the wire contract is untouched.
*Alternatives:* posting to our own HTTP endpoint (needs the plaintext ingest token, which is only stored hashed,
and adds pointless network hops); writing turn rows directly (duplicates logic and drifts over time).

### D3: OTel spans mirror `eval_agent_sdk` exactly; harness attributes are additive
The recorder emits `agent.turn` with `session.id`, `turn.id` and `gen_ai.agent.name`, plus
`gen_ai.operation.name=invoke_workflow` and `gen_ai.workflow.name` when the driver declares a workflow name. It
emits `gen_ai.chat` children with `gen_ai.request.model`, the usage attributes, `eval.cost`, `eval.kind` and the
approximate reasoning tokens, and tool spans named by the tool, with `gen_ai.tool.*` attributes. The attribute
constants and `compute_cost` logic are imported from the backend's existing tracing and cost modules, or ported
verbatim with a test asserting equal output where the backend lacks an equivalent. The additive attributes are
`harness.run_id`, `harness.revision` and `harness.spec_hash`.

### D4: Gateway-only model access through a thin httpx client, not litellm or LangChain
`model_client.py` posts OpenAI-shaped `/chat/completions` requests to `EVAL_GATEWAY_URL` with the agent's
decrypted scoped key. For a fallback it adds `{"fallbacks": ["<group>__fallback"]}`; the gateway REST endpoint
accepts the group name unprefixed, as documented in `reasoning_agent.py`. Forced tool choice uses `tools` and
`tool_choice`. The concrete model is read from the `x-litellm-model-name` response header, thinking from
`message.reasoning_content`, and usage from `usage`. This keeps backend dependencies small and the request shape
explicit.
*Alternatives:* litellm (heavy, and pinned for the agents venv only); LangChain (unnecessary for config drivers).

### D5: A spec's `models` section is the source of the agent's `declared_models`
On promotion (and at registration), `agent.declared_models` is set from the active revision's `models`, using the
same entry shapes, and `handoff_agent_names` is set from the router targets. The existing gateway sync, key
minting, evaluator self-judging checks and `whoami` all keep working, with no knowledge of specs. Direct PATCH of
these two fields on a hosted agent is rejected.

### D6: Staging uses candidate gateway groups, so drafts are testable on their own models
Gateway groups follow `declared_models`, so a draft that changes a model has no group to call. Staging
therefore syncs `<slug>__candidate__<task>` (and `__candidate__<task>__fallback`) only for slots that differ
from the active revision, reusing `gateway_sync`'s create/update/delete with a different name function, and
re-mints the scoped key to include them. Unchanged slots use the primary groups. Promotion re-syncs the primary
groups to the new models and deletes the candidate groups. One staged revision per agent keeps the group count
bounded (at most 2x).
*Alternatives:* per-revision groups (unbounded group growth); testing drafts only when models are unchanged
(would make the eval gate useless for model swaps, the most common risky change).

### D7: Policies are a small, closed set of deterministic types; layering is org first, deny overrides
The policy types (`input_length`, `pattern_guard`, `pii`, `output_schema`) and budgets are defined in
`agent-harness-policies`. The engine evaluates a list of `(source, policy)` pairs per hook, org baseline first,
and threads redactions through in order. It short-circuits on deny, and records non-allow decisions without the
original text. `output_schema` with `on_fail: retry_once` makes the driver issue one corrective call (counted
against budgets). The org baseline is a single versioned row (`harness_org_policy`), seeded from
`harness/org-baseline.yaml` on first start. The shipped baseline is permissive: no required policies, generous
caps, all connectors and providers allowed. That keeps parity out of the box, and tightening is an explicit
operator action.
*Alternatives:* Cedar or OPA. They are more expressive, but bring a new language and runtime to learn, and v1 has
no attribute-based authorization need. The policy record shape (`id`, `type`, `hooks`, `action`, `config`)
compiles to Cedar later if needed.

### D8: Connectors are MCP only; the classifier stays a model slot
The connector registry stores `mcp_stdio` and `mcp_http` definitions. The `mcp` client package is added to the
backend, pinned to the agents venv's version. An `mcp_stdio` connector's `interpreter` is either `agents_venv`
(resolved exactly as `playground_spawn._resolve_interpreter` does, so `agents/routing_mcp` runs with its own
dependencies) or `backend`. Processes start lazily per call in v1, with a scrubbed environment (PATH plus
resolved credential references), as the router script does today. Pooling is a later optimisation. The
context classifier is *not* a connector: it is a `custom`-kind model slot, resolved through the same
`custom_kind_endpoint()` that `whoami` uses, preserving the existing registration model for it.

### D9: The router driver ports the script's routing semantics verbatim
The routing system prompt, retry prompt, `resolve_route` tool schema (with `complexity`), text recovery (the
`<think>` strip, `<tool_call>` tags, fenced or bare JSON, a bare `{"classification": ...}`), the bounded attempts,
the complexity merge with `source`, `heuristic_complexity` (the same regexes and thresholds), the `target_kind`
default of `reasoning`, and the span names and arguments are all ported into `drivers/router.py`. The static
prompt texts become spec fields, with the script's text as the reference spec's value. Routing rules come either
from an inline `rules` list, evaluated by a port of `routing_mcp.server.resolve()`, or from a connector tool. The
reference router spec uses the `routing-rules` connector, which is the untouched `agents/routing_mcp` server.
*Why port rather than import:* importing from `agents/` would couple the backend runtime to the scripts' module
layout and dependencies (langchain). Parity tests (D11) import the scripts instead, which is where coupling
belongs.

### D10: Hand-offs are in-process child invocations under the target's identity
The router's hand-off calls `runtime.invoke(target_agent, input, session=new, parent_run=this_run,
depth=depth+1)`. The child loads the target's own active revision, scoped key, policies and budgets, and
records its own turn under its own agent. The router records only the `handoff_to_<kind>_agent` tool span. This
replaces subprocess spawning and tokens on argv, while keeping the script's observable shape: separate turn,
separate identity, the child's output as the router's output. Spec validation guarantees that each allowed kind
maps to exactly one hosted target, matching the script's "one per kind" limit.

### D11: Parity is proven by golden tests that run both implementations against shared fakes
`backend/tests/harness/parity/` imports the scripts' functions (`chatbot.answer`, `reasoning_agent.solve_one`,
`classifier_router_agent.solve_one`) as existing tests already do via `sys.path`. Each script runs with its LLM
seams faked (litellm `completion`, `ChatOpenAI.invoke`, `httpx.post` for Ollama and the classifier,
`call_resolve_route`, and the spawn functions), capturing events through a stub `AgentClient` transport and spans
through an in-memory exporter. The hosted spec runs with a fake gateway (an httpx `MockTransport` serving
the same scripted responses) and the real `routing_mcp` connector. A normaliser drops ids, timestamps and
`harness.*` attributes, then compares event dicts and ordered `(span name, eval.kind, model, tool name, args)`
tuples. The deviation catalogue (D12) is asserted explicitly.

### D12: Documented parity deviations
1. **The chatbot goes through the gateway.** The script calls Ollama `/api/chat` directly and records the bare
   declared model (`qwen3:8b`). The hosted chatbot calls its `<slug>__default` group and records the
   gateway-reported concrete model (`ollama_chat/qwen3:8b`). Gateway-only access is the harness's core invariant,
   so this is intended. The parity test asserts that `same_model()` treats both as the same model (D17), so evaluator
   eligibility is unchanged.
2. **Hand-off transport.** A subprocess becomes an in-process invocation. Observable events are identical. The
   only addition is the harness ledger link between parent and child runs.
3. **The reasoning agent's `--model` direct mode** (gateway bypass for local testing) has no hosted equivalent.
   Local testing uses a gateway group pointing at Ollama.
4. **Suite replay** (`reasoning_agent.py --suite`) is served by calling the invoke API once per case with
   `reference`. Session grouping is per call unless the caller passes one session id, which the parity test does.

### D13: Evaluation gates reuse suites and deterministic scoring, in test mode
`gate.py` loads the named suite, filters cases by `categories`, and invokes the staged revision in test mode for
each case (sequentially, respecting budgets). It scores each case with the existing reference-correctness
function from `app/core/scoring`, and stores per-case results and the pass rate in
`agent_spec_revision.gate_result`. It waits while the benchmark runner reports that it is measuring, using the
same check live evaluation uses. Cases without an expected answer are counted as `unscored` and excluded from the
pass rate. A gate with zero scored cases fails, to avoid vacuous passes. Gates run as background tasks whose
status the client polls.

### D14: Session history is derived from recorded turns
`single_shot` history reads the session's prior `ok` turns (their input and output) from `agent_turn`, ordered by
start time and capped at `history.max_turns`. This matches the script's REPL, which appends only successful
exchanges, needs no new table, and makes history reflect exactly what was recorded (including output redactions).
A per-session asyncio lock enforces one in-flight turn per session.

### D15: Data model

```
agent                 + runtime ('external'|'hosted', default 'external'), active_revision_id (nullable FK)
agent_spec_revision   id, agent_id FK cascade, number, spec JSON, spec_hash, status(draft|staged|active|retired),
                      created_at, created_by, note, gate_result JSON null, staged_at, activated_at, retired_at
                      unique(agent_id, number); partial-unique "one active" / "one staged" enforced in repo
harness_connector     id, name unique, transport, config JSON, tools JSON, credential_env JSON, timeout_s,
                      enabled, created_at, updated_at
harness_org_policy    id, version, policy JSON, policy_hash, updated_at, updated_by
harness_run           id, agent_id FK cascade, revision_id FK, spec_hash, traffic(live|test|gate),
                      turn_external_id, session_external_id, parent_run_id FK null, depth, status, error,
                      decisions JSON, usage JSON, started_at, ended_at
harness_audit_event   id, ts, actor, action, target_type, target_id, details JSON   (no update/delete API)
```

As built: `active_revision_id` is a plain integer pointer, not a foreign key, so the agent/revision pair has no
circular constraint (the revision's `status` is the source of truth); `harness_run` also stores `revision_number`,
`input`, `reference`, `output` and `spans`, so test and gate runs (which have no `agent_turn`) are fully inspectable.

The scoped key reuses `agent.playground_gateway_key_enc`, which is reasoned about in `gateway_sync` as "the
agent's stored scoped key". It is renamed only in code comments, with no schema churn. Test and gate runs record
no `agent_turn` rows: their outputs and spans live in `harness_run` (with spans exported under a
`harness.traffic` attribute).

### D16: API surface (new router `/api/harness`)

```
GET  /schema/agent-spec.v1.json
POST /validate                                  {spec} -> {ok, errors[], spec_hash}
POST /agents                                    register hosted agent from spec
GET  /agents/{id}/revisions | /revisions/{n}
POST /agents/{id}/revisions                     {spec, note} -> draft (or existing on equal hash)
POST /agents/{id}/revisions/{n}/stage | /unstage | /promote {gate?:bool} | /rollback
GET  /agents/{id}/revisions/{n}/gate            gate status/result
POST /agents/{id}/invoke                        {input, session_id?, reference?, mode: live|test}
GET  /agents/{id}/runs | /runs/{run_id}
CRUD /connectors ; GET /connectors/{name}/tools
GET/PUT /org-policy ; GET /org-policy/compliance
GET  /audit?target_type&target_id&since&until
```

The invoke status mapping is: 200 with a body status of `ok`, `error`, `denied`, `budget_exceeded` or `timeout`
(the turn happened); 403 `agent_paused`; 404; 409 `session_busy` or `no_active_revision`; 422 `not_hosted`; 429
`concurrency_limit`; 503 `gateway_not_configured` or `no_scoped_key`.

### Example: the reference reasoning spec (abridged)

```yaml
apiVersion: harness/v1
kind: AgentSpec
name: reasoning-agent-hosted
profile: reasoning
models:
  classification: qwen2.5:0.5b
  reasoning: qwen3:8b
  generation: gemma4:e4b
instructions: { system_prompt: null, skills: [] }
driver:
  type: pipeline
  workflow_name: reasoning-pipeline
  output: verify
  steps:
    - { id: classify, type: llm, model: classification, kind: classify, system_prompt: false, record_thinking: false,
        prompt: "In a few words, classify the following problem by domain and difficulty (for example: \"arithmetic, easy\" or \"logic puzzle, hard\"). Do not solve it.\n\nProblem: {input}" }
    - { id: plan,  type: llm, model: reasoning,  kind: plan,  system_prompt: true, record_thinking: true,
        prompt: "Break the following problem into a short numbered plan. Do not solve it yet.\n\nProblem: {input}" }
    - { id: solve, type: llm, model: generation, kind: solve, system_prompt: true, record_thinking: true,
        prompt: "Problem: {input}\n\nPlan:\n{steps.plan.output}\n\nFollow the plan and work through the problem step by step." }
    - { id: verify, type: llm, model: reasoning, kind: verify, system_prompt: true, record_thinking: true,
        prompt: "Problem: {input}\n\nWorking:\n{steps.solve.output}\n\nCheck the working for mistakes, then restate the result as: Final answer: <answer>" }
budgets: { max_llm_calls: 4, timeout_s: 600 }
governance: { owner: platform-team, data_classification: internal,
              eval_gate: { suite: starter, categories: [reasoning], min_pass_rate: 0.5 } }
# (The shipped harness/reference/reasoning.yaml omits eval_gate: the script has no gate, and seeding must not depend
#  on live model quality. Gating is shown in harness/README.md and covered by the gate tests.)
```

Template rendering uses `{input}` and `{steps.<id>.output}` only, with literal braces escaped as `{{`/`}}`. It is
implemented with a restricted formatter, never `str.format` on untrusted attributes.

### D17: `same_model()` ignores LiteLLM's local-provider prefix (found during implementation)
A gateway-routed call is recorded with the concrete model the gateway reports, e.g. `ollama_chat/qwen3:8b` for the
model the registry calls `qwen3:8b`. Before this change `same_model()` treated those as different models, so an
evaluator `qwen3:8b` could judge turns its own model produced through the gateway - for hosted agents, and already for
the gateway-routed script agents. `app/core/eligibility.py` now compares local references without an `ollama_chat/`
or `ollama/` prefix (`same_family()` likewise). This fixes the self-judging exclusion for every gateway-routed agent
without touching `agents/`, and is what makes deviation D12.1 eligibility-neutral.

### D18: A denied input is withheld from the recorded turn
`input` policies run before `turn.start` is recorded: a redacted input is recorded redacted, and an input that is
denied is recorded as `[input withheld: denied by policy '<id>']`, so a policy that blocks personal data never stores
it through the turn record.

### D19: Revisions enforce data-sharing acknowledgments (gap found after implementation)
Registration went through the registry's `create_agent`, which checks provider acknowledgments, but revisions never
did - so a revision could put a hosted provider's model (a new slot model, a fallback, or later a tier) in front of
traffic with no acknowledgment. `governance.require_provider_acks` now runs the registry's own check over every model
of the revision at stage, promote and rollback, before any change, and again in `activate` (which a passing gate
calls later). The requests accept `provider_acks`, recorded on the agent and audited as `agent.provider_ack`; a
missing one is the same `422 ack_required` registration returns, and the Harness tab offers "Acknowledge and
<action>". Drafts stay free to create: nothing is sent anywhere until a revision is staged.

## Risks / Trade-offs

- **[Risk] Backend process load and blast radius.** Long hosted turns share the backend's event loop and
  resources. → Mitigation: all I/O is async; per-agent and global concurrency limits; a wall-clock timeout
  cancels work; connectors are out of process. D1 keeps a path open to a worker process.
- **[Risk] Ported router logic drifts from the script over time.** → Mitigation: the golden parity suite runs in
  CI and fails on any divergence. Script changes and harness changes both trip it.
- **[Risk] Hosted traffic perturbs benchmark measurements** (shared local Ollama). External agents have the same
  issue today. → Mitigation: gates wait for measurement (D13). Live hosted traffic is production traffic and is
  not paused; this is documented, with a future org-policy option to defer during benchmarks.
- **[Risk] Candidate groups leak if staging is interrupted.** → Mitigation: stage and unstage are idempotent,
  `GET /org-policy/compliance` reports orphaned candidate groups, and deleting the agent removes all
  `__candidate__` groups for its slug.
- **[Risk] Regex PII detection misses or over-matches.** → Mitigation: it is documented as best-effort and
  deterministic; patterns are unit-tested with positive and negative fixtures; deny mode is available where
  over-blocking is preferable.
- **[Risk] `mcp` backend dependency drift against the agents venv.** → Mitigation: pin to the same version as
  `agents/requirements.txt`, and add a test that asserts the two pins match.
- **[Trade-off] No HITL or `tool_loop` in v1.** Some Q&A and chatbot use cases want model-chosen tools. This was
  accepted to keep v1 deterministic and fully governable; `driver.type` and the hook model are designed so
  `tool_loop` plus an `ask` decision slot in later.
- **[Trade-off] The scoped key is stored reversibly**, extending the playground's encrypted-at-rest exception to
  hosted agents. → Mitigation: the same `secrets.decrypt` single-caller discipline; decryption happens only in
  the model client; there is a leak test like `test_agent_secret_leaks.py`.

## Migration Plan

1. Ship the migration (additive columns and tables, `runtime` defaulting to `external`). Existing agents are
   unaffected, and downgrade drops the new tables and columns.
2. Ship the runtime behind the existing configuration. Hosted endpoints return 503 until `EVAL_GATEWAY_URL`,
   the gateway admin key and `EVAL_SECRET_KEY` are set.
3. Seed the org baseline from `harness/org-baseline.yaml` (permissive), and register the `routing-rules` and
   `kb-search` connectors through `make harness-seed`, which also registers the reference specs as hosted agents
   suffixed `-hosted`, so they live side by side with the script agents for comparison.
4. Rollback: pause hosted agents (the kill switch) or downgrade the release. Script agents and the playground are
   untouched either way.

## Open Questions

- Should a global (not per-agent) concurrency cap for hosted runs be configurable from the org baseline, or only
  from an environment setting? Either fits the design; the default is an environment setting
  (`EVAL_HARNESS_MAX_CONCURRENCY`, default 8).
- How long should test and gate runs be retained before pruning? The default is to keep them all, with a pruning
  job deferred.
