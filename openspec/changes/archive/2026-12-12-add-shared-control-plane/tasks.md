# Tasks

## 0. Prerequisites

- [ ] 0.1 Archive `add-config-first-agent-harness`, `add-tiered-model-routing`, `add-harness-task-catalog` and
  `add-classification-aware-model-routing` in that order. Then reconcile the live-evaluation requirement's sentence
  "Turns of external agents SHALL be evaluated as before" with this change's external gate. Verify
  `openspec validate add-shared-control-plane --strict` passes

## 1. One decision service (hosted refactor first)

- [x] 1.1 Create `app/control/` and move `classification.py` into it, with `app.harness.classification` kept as a
  re-export. Verify the classification tests pass unchanged
- [x] 1.2 Extract `control.decide(...)` from `RunContext.resolve_slot` and `_provider_decision`, and the `pre_model`
  policy evaluation, returning a `ControlDecision` (D2, D4). Make `RunContext.chat` and `classify` call it. Verify
  the full harness suite, the parity suite and the reference-spec hashes are unchanged (D14)
- [x] 1.3 Add the per-turn budget store keyed by (agent, turn) for external turns, generalised from `BudgetMeter`.
  Verify the call, token and cost caps with unit tests, including the "sixth call is refused" scenario

## 2. Data model and registry

- [x] 2.1 Add migration 0026:
  - `control_decision` and `control_turn_usage`;
  - the `agent` columns `data_classification`, `enforcement_mode`, `policy_fallbacks` and `connector_allowlist`;
  - `agent_turn.governance`;
  - existing external agents become `internal` and `enforce`;
  - the org baseline gets `min_external_enforcement: enforce`.

  Verify it with an upgrade/downgrade test on a populated database
- [x] 2.2 Extend registration and settings for external agents with the governance fields, validation and the org
  floor (`min_external_enforcement`), each change audited as `agent.governance.update`. Verify the three
  agent-registry scenarios through the API
- [x] 2.3 Sync each external policy fallback to `<slug>__<key>__policy` and include it in the virtual key's
  models. Verify with the mock gateway that the group and key scope exist
- [x] 2.4 Mint virtual keys with metadata `{agent_id, agent_slug, runtime}`, and add an idempotent job that updates
  existing keys through `/key/update`. Verify with the mock gateway, and that a rerun changes nothing

## 3. Decision API and gateway guard

- [x] 3.1 Add `POST /api/control/v1/decide` and `/usage`, authenticated with `EVAL_CONTROL_TOKEN`. They write
  ledger rows and honour enforcement modes. Verify every agent-control-plane model-call scenario with API tests,
  including monitor mode and the unmanaged-key refusal
- [x] 3.2 Write `gateway/control_guard.py` (LiteLLM `CustomLogger`):
  - the pre-call hook applies allow, substitute, redact and deny;
  - the success and failure hooks report usage;
  - the 2-second timeout and fail-closed behaviour (D6);
  - hosted keys are skipped.

  Register it in `gateway/config.yaml`. Verify with unit tests against a stub decision service, then live against
  the running gateway (a refused call never reaches Ollama, and a substituted call is answered by the fallback group)
- [ ] 3.3 Measure the guard's added latency on 200 local calls and record the p95 in the gateway README. Verify it
  is under 30 ms, or record the measured figure and the reason

## 4. Routing, connectors and evaluation

- [x] 4.1 Add `POST /api/control/v1/route`, running the catalog router's classify, complete and resolve steps for an
  external router with its platform-held control key. Verify the "same route as a hosted router" and "child
  inherits the classification" scenarios with fakes
- [x] 4.2 Add `require_catalog_routing` to the org baseline: hosted validation rejects non-catalog routers, and it
  drives the `catalog_bypass` reconciliation. Verify both
- [x] 4.3 Add `POST /api/control/v1/connectors/{name}/tools/{tool}`, with the three allowlists, server-side
  credentials and ledger rows. Verify the two connector scenarios with the real `kb-search` connector
- [x] 4.4 Extend the evaluation gate to external turns: the strictest recorded classification, else the agent's
  own. Verify both live-evaluation scenarios

## 5. Reconciliation and governance status

- [x] 5.1 Add `llm_calls` to the SDK's `turn.end`, and reconcile each turn at `apply_turn_end` into
  `agent_turn.governance`. Verify both trace-ingestion scenarios and the older-SDK fallback
- [x] 5.2 Compute each agent's governance status over the last 7 days, and return it on the agent APIs. Verify each
  status: `governed`, `monitored`, `ungoverned` and `unknown`

## 6. SDK and reference agents

- [x] 6.1 Add `AgentClient.models()` (`chat`, `headers`), `route()` and `tool()` with `ControlDenied` and
  `ControlUnavailable`. Verify with SDK unit tests against a fake gateway and platform
- [x] 6.2 Move `chatbot.py` to the governed client, removing `--ollama-url`, and remove `reasoning_agent.py`'s
  direct `--model` path. Verify the reference-agent tests, and that a refused call fails the turn visibly
- [x] 6.3 Make `classifier_router_agent.py` route through `client.route()` by default, keeping `--routing rules`
  through `client.tool("routing-rules", ...)`. Pass child credentials through the environment, and the
  classification and route id as flags. Verify the router tests, the parity suite in rules mode, and that no
  credential appears in the child's arguments
- [x] 6.4 Make the playground spawn pass credentials through the environment. Verify the agent-playground scenario

## 7. UI

- [x] 7.1 Add the governance fields to the Register an external agent form and to agent settings. Verify with
  vitest
- [x] 7.2 Add the governance badge on the Agents list and a Governance tab (status, settings, filterable decisions
  with their reasons). Add "Agent governance" to the audit log filter. Verify with vitest

## 8. Docs, live proof and the brief

- [x] 8.1 Document the control plane, the guard's configuration, enforcement modes, reconciliation and the
  deployment guidance (D13) in `README.md`, `gateway/README.md`, `agents/README.md` and `harness/README.md`. Verify
  doc tests for the YAML and command examples
- [x] 8.2 On the live platform, with the guard deployed:
  - an external chatbot in `enforce` with a local fallback answers a request containing an email address locally,
    with nothing sent to Azure;
  - the same agent, lowered to `monitor` after lowering the org floor, records a would-substitute, then is
    restored to `enforce`;
  - a direct Ollama call by an unmodified old chatbot marks the turn and the agent `ungoverned`;
  - the external router's route matches the hosted catalog router's on the same input.

  Verify each in the decision ledger
- [x] 8.3 Update the published decision brief (https://claude.ai/artifact/Ey34Y9CoBGM495Z3zkiWA5) to reflect what is
  now in place: investment #1 is delivered, the minimum controls are enforced, catalog routing and connectors are
  shared, the remaining investments are re-ranked, and the external agents' cons are revised. Verify the page is
  republished at the same link
- [ ] 8.4 Run the full backend and frontend suites, lint, the parity suite and `openspec validate --strict`, and
  verify all pass

## 9. Follow-up: external traces and connector tools (found live with `chatbot-external`)

- [x] 9.1 The decide answer carries the classification reasons; the guard returns the decision in `x-eval-*` response headers; the SDK records them (and connector calls) on its spans; `GET /api/control/v1/connectors` lists an agent's tools with schemas; the reference chatbot offers them to its model (`--tools auto`) or retrieves first (`--retrieve`). Tests: `tests/control/test_external_traces.py`.
