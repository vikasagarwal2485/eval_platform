# Design: shared control plane

## Context

See proposal.md for motivation. The relevant current state:

- **Hosted enforcement lives in the harness.**
  - `app/harness/classification.py` classifies requests.
  - `RunContext.resolve_slot` and `_provider_decision` check providers and apply policy fallbacks.
  - `PolicyEngine` runs the `input` / `pre_model` / `output` policies.
  - `BudgetMeter` enforces budgets.
  - All of it runs in the backend process, and only for hosted turns.
- **The gateway is a LiteLLM proxy (1.105.1).**
  - The platform syncs per-agent groups `<slug>__<key>` and mints a scoped virtual key per agent with
    `/key/generate` (`gateway_sync.mint_virtual_key`).
  - Keys carry no metadata today.
  - LiteLLM supports custom callbacks (`litellm_settings.callbacks`) whose `async_pre_call_hook` can rewrite or
    reject a request, and whose success hooks see usage.
- **External agents.**
  - `chatbot.py` calls Ollama directly.
  - `reasoning_agent.py` uses the gateway unless `--model` is given.
  - `classifier_router_agent.py` calls the classifier directly (custom kind), resolves routes from `routes.yaml`
    over MCP, and spawns children with tokens as arguments.
  - The SDK (`eval_agent_sdk`) sends `turn.start` / `turn.end` (with `models`) to ingest and OTel spans to the
    collector.
- **Live evaluation** gates evaluators by classification for hosted turns only (`_allowed_evaluators`).
- **The decision brief** this change implements is published at
  https://claude.ai/artifact/Ey34Y9CoBGM495Z3zkiWA5. It ranks investments #1 (gateway enforcement for external
  agents), #5 (a migration path) and #7 (reuse) as part of this change's territory.

## Goals / Non-Goals

**Goals:**
- **One decision implementation for both runtimes.** A model call from an external agent and one from a hosted
  agent with the same agent level, input and baseline get the same decision.
- **Enforcement where an external agent cannot opt out.** The gateway is the only holder of provider credentials,
  so it is the chokepoint.
- **Bypasses are detectable** even when the network allows them.
- **Adoption breaks no running agent:** a monitor mode first, and enforcement after review.

**Non-Goals:**
- **Network egress control.** Firewalling Ollama, Azure or the classifier is deployment guidance (D13), not code.
- **Classifying or filtering model outputs** for external agents.
- **Governing an external agent's own non-LLM calls** (its databases, its APIs).
- **Per-tenant baselines; replacing LiteLLM; cross-turn (daily or monthly) budgets.**
- **Changing the hosted spec format.**

## Decisions

### D1: Enforce in a gateway guard that asks the platform's decision service

`gateway/control_guard.py` is a LiteLLM `CustomLogger`, registered in `config.yaml` `litellm_settings.callbacks`.
Its `async_pre_call_hook`, for every routed request made with an **external** agent's key:
1. Reads the key's metadata (`agent_id`, `runtime`) and the request headers (D3).
2. Calls `POST {EVAL_CONTROL_URL}/api/control/v1/decide` with the service token, the group, the messages and the
   headers.
3. Applies the answer:
   - **`allow`:** unchanged;
   - **`substitute`:** rewrites `model` to the fallback group;
   - **`redact`:** replaces the messages;
   - **`deny`:** raises an HTTP 403 with `{code, reason, decision_id}`.

Its success and failure hooks report usage to `POST /api/control/v1/usage` for per-turn budgets and the ledger.

*Alternatives considered:*
- **A platform proxy that agents call instead of the gateway.** Rejected: an agent holding a gateway key could still
  call the gateway directly, so the proxy would not be a chokepoint.
- **A guard that evaluates rules locally from a synced snapshot.** Rejected: classification, PII detection and
  policies would be duplicated in a second process and drift from the hosted code.
- **Enforcement in the SDK.** Rejected: it runs in the agent and can be bypassed.

### D2: One decision service, used by the hosted runtime too

The rules move from `app/harness/` into `app/control/`:
- `classification.py` moves as is;
- the provider check and policy fallback logic is extracted from `RunContext.resolve_slot`;
- the `pre_model` / `input` policy evaluation reuses the `PolicyEngine`;
- per-turn budget accounting is generalised from `BudgetMeter` with a store keyed by (agent, turn).

`control.decide(agent, key, messages, *, turn, declared)` returns a `ControlDecision`:
- `decision`, `group`, `messages`, `classification`, `reasons`, `provider`, `policies`, `baseline_version`,
  `mode`, `decision_id`.

`RunContext.chat` and `classify` call the same function, so the two runtimes cannot drift.

Every hosted decision is also written to the control ledger (D9), so there is one ledger.

**Hosted keys are marked and not checked twice.** They carry `runtime: hosted`. They are platform-held, encrypted
and never leave the backend, so the guard records `enforced_by: harness` and skips the second check. The hosted
harness has already applied the identical decision in-process, with richer context: the raw turn input before
redaction, tiers and the cost ceiling.

*Alternative considered: checking hosted calls in the guard as well, for defence in depth.* Rejected for now: it
would double the hop latency on every hosted call for keys that external code never holds. The audit of
`runtime: hosted` key issuance covers misuse.

### D3: Identity comes from the key; turn and classification come from headers

- **Key metadata.** `mint_virtual_key` sends `metadata: {agent_id, agent_slug, runtime}` on `/key/generate`. The
  migration task updates existing keys with `/key/update`.

  A key without metadata is treated as an **unknown agent** and refused with `code: unmanaged_key`. That is the
  default (`EVAL_CONTROL_UNMANAGED_KEYS=deny`). `monitor` exists for a platform that must migrate keys while agents
  are running; it allows the call and records an `unmanaged_key` decision.
- **Headers**, which the SDK's governed client sends (D11):
  - `x-eval-turn-id` and `x-eval-session-id`: per-turn budgets, ledger correlation and reconciliation;
  - `x-eval-data-classification`: the caller's label. It can **only raise** the level; a looser value is recorded
    as ignored, exactly like hosted (`add-classification-aware-model-routing` D1);
  - `x-eval-route-id`: the route decision behind a hand-off (D8).
- **Missing headers.** A request without a turn id is still decided per call, recorded with `turn: null`; per-turn
  budgets do not apply. That turn's reconciliation then finds no matching decisions, so missing headers show as
  partly governed rather than going unnoticed.

### D4: What a decision checks, in order

1. **Resolve.** Look up the agent and resolve the group `<slug>__<key>` to its declared key and model reference, then
   to provider tags. This reuses `validate.provider_tags` and is cached per (agent, declared models version).
   - A group that isn't the agent's own is refused (`group_not_owned`). LiteLLM's key scope already prevents this;
     the check is kept for the ledger.
2. **Classify.** Take the strictest of:
   - the agent's level;
   - the header label;
   - org `classify_as` policies matched on the request's **user and tool** messages (raw, before any redaction).

   System and assistant messages are not scanned: the agent wrote them, or the model did earlier in the turn.
3. **Check the provider.** Run the org baseline `allowed_providers` for that level. If not allowed:
   - **substitute** the agent's `policy_fallback` for that key (group `<slug>__<key>__policy`), checked the same
     way;
   - otherwise **deny**.
4. **Apply org policies.** Run the `pii` / `pattern_guard` policies whose hooks include `input` or `pre_model` on
   the outgoing messages:
   - `deny` refuses;
   - `redact` replaces the matched text;
   - `classify` was already applied in step 2.
5. **Check budgets.** Compare the org `budget_caps` (`max_llm_calls`, `max_total_tokens`, `max_cost_usd`) with the
   turn's recorded usage; refuse with `budget_exceeded` when they are reached.
6. **Record.** Write the ledger row, and return the decision.

**Hosted calls** enter at step 2 with the turn's raw input, as today. Tiers and the cost ceiling stay in the harness,
because they need the spec.

### D5: Enforcement modes and rollout

Each external agent has `enforcement_mode` set to `enforce` or `monitor`.
- **`monitor`:** the decision is computed and recorded with `mode: monitor` and the decision it would have made,
  but the guard returns `allow` with the original request.
- **The org floor.** The org baseline gains `min_external_enforcement` (`monitor` | `enforce`; shipped as `enforce`,
  see Defaults below).
  An agent cannot be set below it, and raising it to `enforce` is refused while a monitored agent still has
  would-deny decisions in the last 7 days, unless `accept_impact` is passed. This mirrors the catalog's
  stranded-router guard.
- **Defaults.** New registrations default to `enforce`, and migration 0026 sets existing external agents to
  `enforce` too. The operator confirmed no external agent is running, so there is no traffic to observe first. The
  shipped `min_external_enforcement` is therefore `enforce`. `monitor` remains for an agent onboarded later that
  needs observing first, and only if an operator lowers the floor.

### D6: Failure behaviour

- **The guard calls the service with a 2-second timeout.** On a timeout or error:
  - for an agent known to be in `monitor` mode (cached for 60 seconds), the call is allowed and the failure is
    logged;
  - otherwise it fails closed with 503 `control_plane_unavailable`.

  `EVAL_CONTROL_FAIL_MODE=open` exists only for local development, and the platform warns when it is set.
- **The decision service never calls a model.** A decision costs one database read for the agent (cached), the
  regex and PII scan, and one ledger write.

### D7: Reconciliation and governance status

- **The SDK reports call counts.** `turn.end` gains `llm_calls`, the number of `Turn.llm_call()` records. An older
  SDK without it falls back to "`models` is not empty".
- **Each turn is reconciled at `turn.end`** (`apply_turn_end`), by comparing the decisions recorded for (agent, turn
  external id):

| Turn | `turn.governance` |
|---|---|
| no model calls | `none` |
| every reported call has a decision | `governed` |
| some calls have none | `partial` |
| calls but no decisions at all (a direct provider call or missing headers) | `ungoverned` |
| a router-kind turn that handed off with no route decision, while `require_catalog_routing` is on | `ungoverned`, reason `catalog_bypass` |

- **Agent status** is computed on read over the last 7 days of turns:

| Status | When |
|---|---|
| `ungoverned` | any `ungoverned` or `partial` turn |
| `monitored` | the agent is in monitor mode |
| `governed` | every turn is governed or `none` |
| `unknown` | no turns |

  Hosted agents are always `governed`, since their runtime is the enforcement.

### D8: Catalog routing for external routers

`POST /api/control/v1/route {text, turn_id, data_classification?}`, authenticated with the router's ingest token,
runs the catalog router's classify, complete and resolve steps (`drivers/catalog_router.py`) for that external agent:
- **Models.** It uses the agent's own declared `classification` / `routing` models, through the gateway with a
  platform-held **control key** (`<slug>__control`, minted for routers and stored encrypted), and subject to the
  same decisions.
- **Response:** `{route_id, action, target_kind, intent, domain, difficulty, data_classification, response?}`.
  The router passes `data_classification` and `route_id` to its child, which sends them as headers, so the child
  inherits the level.
- **Org option.** `require_catalog_routing: true` makes validation reject a hosted router not on `rules: catalog`,
  and drives the `catalog_bypass` reconciliation for external routers.

*Alternative considered: give external routers the catalog file and let them resolve it locally.* Rejected: that
spreads the rules again, and the classifier and routing calls would not be governed.

### D9: The control ledger, audit and UI

- **Migration 0026.**
  - A new table `control_decision`:
    - `id`, `agent_id`, `runtime`, `kind` (model | tool | route), `turn_external_id`, `session_external_id`;
    - `group`, `model`, `provider`;
    - `decision`, `would_decision` (monitor mode), `mode`;
    - `classification`, `reasons`, `policies`, `baseline_version`;
    - `tokens`, `cost`, `ts`.
  - A new table `control_turn_usage(agent_id, turn_external_id, llm_calls, tokens, cost)`.
  - New `agent` columns: `data_classification`, `enforcement_mode`, `policy_fallbacks` (JSON: key -> model),
    `connector_allowlist` (JSON).
  - A new `agent_turn` column: `governance`.
- **Audit.** Changes to an external agent's governance settings are audited (`agent.governance.update`), and so are
  key metadata migrations. Decisions are high-volume data, so they go to the ledger, not the audit log.
- **UI.**
  - The Agents list gets a governance badge.
  - Each agent gets a Governance tab: status, settings and a filterable decision list.
  - The audit log filter gets "Agent governance".

### D10: Connectors for external agents

`POST /api/control/v1/connectors/{name}/tools/{tool} {arguments, turn_id}`, authenticated with the ingest token,
runs `connectors.call_tool`:
- the tool must be in the agent's `connector_allowlist`, the org's `allowed_connectors` and the connector's own
  allowlist;
- credentials are resolved server-side;
- a `kind: tool` ledger row is written.

Hosted agents keep calling connectors in-process and write the same ledger row.

### D11: The SDK's governed client

- **`AgentClient.models(gateway_url, gateway_key)`** returns a small OpenAI-compatible client:
  - `chat(key, messages, **kw)` addresses `<slug>__<key>`, with the slug discovered through `whoami`;
  - inside a `turn()` it sends the D3 headers automatically and records the call in `llm_calls`;
  - `headers(turn)` gives the same headers for framework clients, for example
    `ChatOpenAI(default_headers=...)`.
- **`AgentClient.route(text, turn)` and `AgentClient.tool(connector, tool, args, turn)`** wrap D8 and D10.
- **A gateway 403 or 503** surfaces as a `ControlDenied` / `ControlUnavailable` exception carrying the reason; the
  agent decides how to fail its turn.

### D12: Reference agents

- **`chatbot.py`.** `--gateway-url` and `--gateway-key` are required; the group comes from `whoami` (`default` key);
  `--ollama-url` is removed.
- **`reasoning_agent.py`.** `--model` (the direct path) is removed.
- **`classifier_router_agent.py`.**
  - Routes through `client.route()` by default.
  - `--routing rules` keeps the `routes.yaml` connector path for the parity suite. It is now called through
    `client.tool("routing-rules", "resolve_route", ...)`, not a local MCP subprocess.
  - Children get their credentials through the environment (`EVAL_AGENT_TOKEN`, `EVAL_GATEWAY_KEY`) and the
    classification and route id as flags.
- **Playground spawn** passes credentials through the environment, too.

### D13: Deployment guidance (documented, not enforced in code)

- Provider credentials exist only in the gateway's environment.
- Ollama, the classifier and cloud endpoints are reachable only from the gateway and backend hosts: Ollama bound
  to a private interface, and egress rules for agent hosts.
- Agent hosts get the gateway URL and their virtual key, nothing else.

D7's reconciliation is the backstop where the network is not locked down.

### D14: Hosted refactor keeps behaviour identical

The hosted path's decisions, recorded events, span attributes and spec hashes are unchanged. The parity suite and
the classification tests run unmodified, and pass, after the move to `app/control/`.

## Risks / Trade-offs

- **[A backend outage stops external model calls (fail-closed)]** → This is the safe direction. The monitor-mode
  exemption keeps monitored agents running, the 2-second timeout bounds the delay, and the health check reports it.
- **[Extra latency per external call]** → One local HTTP hop: a cached agent lookup, a regex scan and one insert.
  Target p95 under 30 ms, measured in tasks.
- **[PII false positives in agent conversations]** → Every raise names its policy; the safe outcome is a local
  fallback, not a failure, when the agent declares one; and an operator can lower one agent to `monitor` while a
  noisy policy is tuned.
- **[Header spoofing]** → A header can only raise the classification. A fake turn id can evade per-turn budgets, but
  the calls still get decisions and show in the ledger. Cross-turn caps are a non-goal, listed for a follow-up.
- **[An agent bypasses the gateway entirely]** → Not preventable in code. D13 limits the network, and D7 marks the
  turns and the agent `ungoverned`, visible on the Agents list.
- **[An agent bypasses the SDK, so no events]** → Then it also has no evaluation and no presence on the platform.
  Its key's gateway decisions still show in the ledger with an unknown turn.
- **[Existing agents go straight to `enforce`, with no observation period]** → Accepted by the operator: no
  external agent is running. The live proof (task 8.2) exercises the enforced path end to end before any agent
  restarts.
- **[Key metadata migration misses a key]** → `unmanaged_key` refusals name the alias, and the migration job is
  idempotent and reports every key it could not update.
- **[Monitor mode lasts forever]** → `min_external_enforcement` and a would-deny count on the Governance tab make
  the remaining risk visible and promotable.

## Migration Plan

1. Archive the four prerequisite changes.
2. Ship `app/control/` with the hosted refactor; parity and classification suites pass unchanged.
3. Ship migration 0026: existing external agents get `enforce` and the classification `internal`, and the org
   baseline gets `min_external_enforcement: enforce`.
4. Update key metadata for every agent, then deploy the guard with `EVAL_CONTROL_UNMANAGED_KEYS=deny`.
5. Update the SDK and the reference agents. Agents restart only on the governed client.

**Rollback:** remove the callback from `gateway/config.yaml` (external calls are then unchecked, as today), and
downgrade 0026. The hosted path is unaffected either way, because it runs the same code in-process.
