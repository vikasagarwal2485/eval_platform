# Tasks

## 1. Foundations

- [x] 1.1 Add `mcp` (same pin as `agents/requirements.txt`) and `jsonschema` to `backend/pyproject.toml`, add a
  test asserting the backend's and agents' `mcp` pins match, and verify the backend installs and the existing test
  suite passes
- [x] 1.2 Create the `backend/app/harness/` package skeleton (design.md, "Architecture") and the top-level
  `harness/` data directory (`reference/`, `schema/`, `connectors/`, `org-baseline.yaml`), and verify `import
  app.harness` succeeds
- [x] 1.3 Add the Alembic migration for `agent.runtime` (default `external`), `agent.active_revision_id`, and the
  tables `agent_spec_revision`, `harness_connector`, `harness_org_policy`, `harness_run` and
  `harness_audit_event` (design.md D15), plus the SQLAlchemy models, and verify `test_migrations.py` upgrades and
  downgrades cleanly with existing agents reading back as `runtime: external`
- [x] 1.4 Extend `AgentKind` with `classification`, `qa` and `generation`, add built-in rubrics for each, and
  verify that registering an external agent of each new kind succeeds and that evaluation picks its kind's rubric
- [x] 1.5 Extract the per-event loop of `POST /api/ingest/v1/events` into a shared `apply_ingest_events(session,
  hub, agent, events)` function used by the route (design.md D2), and verify the full existing ingest and agent
  test suites pass unchanged
- [x] 1.6 Add the append-only audit writer and an `X-Actor` header dependency (defaulting to `unknown`), and verify
  with a unit test that events are written and no update or delete function exists

## 2. Spec schema and validation

- [x] 2.1 Implement the `harness/v1` Pydantic models (`extra="forbid"`) for every section: profile, models (reusing
  the registry's declared-model entry shape), instructions, the three driver configs, steps, connectors,
  policies, budgets, output and governance. Verify unit tests cover a valid minimal spec, the unknown-field
  rejection with its path, and the unknown `apiVersion` rejection
- [x] 2.2 Implement the structural cross-checks (profile and driver agreement, required labels for
  `classification`, a tool step for `qa`, unused or undeclared slots, template variables referencing only `input`
  and earlier steps, unique step and policy ids, hooks supported by each policy type), and verify one test per
  rule in `agent-harness-spec`
- [x] 2.3 Implement the restricted template renderer (`{input}`, `{steps.<id>.output}`, `{{`/`}}` escapes, with no
  attribute or index access), and verify tests for rendering, escaping and the rejection of `{input.__class__}`
- [x] 2.4 Implement canonical-form content hashing, and verify that the YAML and JSON forms of one spec, and a
  reordered or reindented copy, produce the same hash
- [x] 2.5 Implement platform-state validation (skills exist; connectors and tools are registered, enabled and
  allowed by the org; providers are allowed per data classification; budgets are within caps; required policies
  are present; each allowed hand-off kind resolves to exactly one hosted target; no external targets) that
  aggregates all violations, and verify a test where one spec reports several violations at once
- [x] 2.6 Generate `harness/schema/agent-spec.v1.json` from the models with a `make harness-schema` target, add a
  test that fails when the committed file is stale, and verify that an offline `jsonschema` validation of every
  reference spec passes

## 3. Policy engine and budgets

- [x] 3.1 Implement the policy engine (hook dispatch, org-first ordering, threaded redactions, short-circuit on
  deny, decisions recorded without the original text), and verify the deny-overrides and redaction-composition
  scenarios in `agent-harness-policies`
- [x] 3.2 Implement `input_length` and `pattern_guard`, and verify allow, deny and redact unit tests
- [x] 3.3 Implement `pii` (email, phone, payment card with a Luhn check, IP, national-ID shape) with typed
  placeholders and redact or deny modes, and verify positive and negative fixture tests for each type
- [x] 3.4 Implement `output_schema` (label set with trim and case-insensitive normalisation to the declared
  spelling; JSON Schema via `jsonschema`; `on_fail: deny | retry_once`), and verify the normalisation and
  retry-then-deny scenarios
- [x] 3.5 Implement the budget meter (model calls, tool calls, total tokens, cost, wall clock, hand-off depth,
  checked before and after calls, with platform defaults), and verify that the over-budget call is never made
  and the turn ends `budget_exceeded` naming the budget
- [x] 3.6 Implement the org baseline store (seeded from `harness/org-baseline.yaml` on first start, versioned,
  audited on change) and the compliance report listing out-of-compliance active revisions and orphaned
  candidate groups, and verify that tightening a cap reports the affected agents

## 4. Model client, recorder and runtime core

- [x] 4.1 Implement the gateway model client (`/chat/completions` over httpx; the scoped key decrypted only here;
  the `fallbacks` body field; `tools` and `tool_choice`; concrete model from `x-litellm-model-name`; usage;
  `reasoning_content`; errors mapped to clear messages), and verify with an httpx `MockTransport` test, including
  the fallback body and the header-missing fallback to the group name
- [x] 4.2 Implement the recorder: build `turn.start` and `turn.end` dicts validated by the existing event
  schemas, feed them to `apply_ingest_events`, emit OTel spans with the SDK's exact names and attributes plus the
  `harness.*` additions, and compute cost and the approximate reasoning tokens the SDK's way. Verify a test that
  compares the recorder's events and spans with `eval_agent_sdk`'s for the same simulated calls
- [x] 4.3 Implement `RunContext` and `runtime.invoke()` (revision resolution for live and test mode, pause and
  `not_hosted` checks, the per-session lock, per-agent and global concurrency limits, wall-clock timeout with
  cancellation, the `harness_run` ledger row with traffic type, status mapping, and test and gate traffic kept
  out of `agent_turn`), and verify tests for each invoke status in design.md D16
- [x] 4.4 Implement skill composition (skills in declared order, then the system prompt, joined by blank lines,
  matching the scripts' `compose_system_prompt`), and verify a unit test against the scripts' helper output for
  the same inputs
- [x] 4.5 Implement session history from prior `ok` turns, with `max_turns` (design.md D14), and verify the
  "successful exchanges only" and "bounded" scenarios

## 5. Drivers

- [x] 5.1 Implement the `single_shot` driver (one call, optional history, `output_schema` retry hook), and verify
  with unit tests for the chatbot, classification and generation profiles
- [x] 5.2 Implement the `pipeline` driver (`llm` steps with the `system_prompt` and `record_thinking` flags and
  the `kind` label; `tool` steps through connectors; output-step selection; stop on first failure; workflow
  name), and verify the "steps see earlier outputs" and "failed step stops the pipeline" scenarios
- [x] 5.3 Port the router routing step (routing and retry prompts from the spec; the `resolve_route` tool schema
  with `complexity`; forced `tool_choice`; text recovery; bounded corrective retries; summed usage; one
  `routing` span whose output is the decision), and verify unit tests mirroring
  `test_classifier_router_agent.py`'s routing cases
- [x] 5.4 Port `heuristic_complexity` and the complexity merge (with `source`), plus inline-rule resolution with
  first-match, `*` and `min_confidence` semantics, and verify table-driven tests that assert identical results to
  `agents/routing_mcp/server.resolve` and `heuristic_complexity` for a shared fixture set
- [x] 5.5 Implement the router's classify step from the classifier slot via `custom_kind_endpoint()` (a
  `classify` tool span with the endpoint as its model), and its actions (short-circuit span, unmatched turn
  error, hand-off), and verify the short-circuit and unmatched scenarios
- [x] 5.6 Implement hand-offs as child invocations (target resolved by kind from the active revision's targets,
  defaulting to `reasoning`; new session; the target's own identity, policies and budgets; parent/child run
  links; depth limit; span arguments carrying the target's registered name; failure propagation), and verify
  the "target records its own turn", "paused target" and "depth bounded" scenarios

## 6. Connectors

- [x] 6.1 Implement the connector registry CRUD with environment-reference-only credentials (rejecting literal
  secrets), tool allowlists, enable and disable, delete-blocking while in use, and auditing, and verify API
  tests for each `agent-harness-connectors` scenario
- [x] 6.2 Implement the MCP client for `mcp_stdio` (interpreter `agents_venv` resolved like
  `playground_spawn._resolve_interpreter`, or `backend`; a scrubbed environment; lazy start per call; timeout;
  crash isolation) and `mcp_http`, and verify a test that calls the real, unmodified `agents/routing_mcp` server
  through the connector
- [x] 6.3 Implement `GET /connectors/{name}/tools` (live tool listing), and verify that it lists `resolve_route`
  for the routing connector
- [x] 6.4 Enforce runtime mediation (spec list, connector allowlist and org allowance; `pre_tool` and
  `post_tool` policies; tool-call budget; tool spans), and verify the "disabled connector", "tool not on the
  allowlist" and "slow tool times out" scenarios
- [x] 6.5 Add a test asserting that a resolved connector credential never appears in spans, run records or API
  responses (modelled on `test_agent_secret_leaks.py`)

## 7. Registry and gateway integration

- [x] 7.1 Implement hosted registration from a spec (deriving name, kind, declared models and hand-off targets;
  revision 1; issuing the ingest token; running the gate when it is required), and verify the "registering from
  a spec" and "invalid spec registers nothing" scenarios
- [x] 7.2 Reject direct edits of declared models and hand-off targets on hosted agents, and reject marking them
  playground-eligible, and verify API tests for both rejections
- [x] 7.3 Extend `gateway_sync` key minting to hosted agents (on registration, declared-model change, staging,
  unstaging, promotion, rollback and rotation) with failures reported but non-blocking, and verify the
  `gateway-model-sync` delta scenarios with the existing fake gateway
- [x] 7.4 Add candidate group sync (`<slug>__candidate__<task>` and its fallback, only for changed slots, removed
  on unstage or promotion) and verify that staging a model change creates exactly the changed slots' candidate
  groups
- [x] 7.5 Extend pause, resume and delete for hosted agents (invocations and hand-offs rejected while paused;
  delete cascading to revisions, runs, primary and candidate groups; delete blocked while the agent is a
  hand-off target), and verify the `agent-registry` delta scenarios
- [x] 7.6 Enforce data-sharing acknowledgments on revisions (design.md D19): stage, promote and rollback check
  every model the revision names (slot, fallback, tier) like registration, accept `provider_acks` (recorded and
  audited), and reject with `ack_required` before any change; the Harness tab offers acknowledge-and-retry. Verify
  with `tests/harness/test_revision_provider_acks.py` and the Harness tab vitest

## 8. Governance

- [x] 8.1 Implement revisions (sequential numbering, immutability, the no-op on equal hash, rejection of a profile
  change, the one-active and one-staged invariants, auditing), and verify the `agent-harness-governance` revision
  scenarios
- [x] 8.2 Implement stage and unstage plus test-mode invocation (candidate groups, key re-mint, test runs kept
  out of live turns and metrics), and verify the "staged revision answers with its new model" and "test runs do
  not pollute live metrics" scenarios
- [x] 8.3 Implement the evaluation gate (suite and category selection; sequential test-mode replay; reference
  scoring via `app/core/scoring`; unscored cases excluded; zero scored cases fails; waiting while the benchmark
  runner is measuring; per-case results on the revision; background task with pollable status), and verify the
  failing, passing and waiting gate scenarios
- [x] 8.4 Implement promote (gate when required; update declared models and targets; sync; re-mint; retire the
  previous revision) and rollback (no gate unless the org requires one), and verify the promotion and "rolling
  back after a bad release" scenarios end to end against the fake gateway
- [x] 8.5 Implement the runs ledger endpoints (list and detail, parent/child links, revision and hash, usage,
  decisions) and the turn-to-run lookup, and verify the "turn traced to spec" and "hand-off chain navigable"
  scenarios

## 9. API surface

- [x] 9.1 Add the `/api/harness` router (design.md D16): schema, validate, agents, revisions, stage, unstage,
  promote, rollback, gate, invoke, runs, connectors, org policy, compliance and audit. Verify API tests for every
  route, including each invoke error status
- [x] 9.2 Publish hosted-run SSE events on the existing per-agent channel (they come for free through
  `apply_ingest_events`), plus `harness_run_finished` with the run status, and verify that an SSE test receives
  `turn_started`, `turn_finished` and `harness_run_finished` for one invocation

## 10. Reference specs, examples and parity

- [x] 10.1 Write `harness/reference/chatbot.yaml`, `reasoning.yaml` and `router.yaml` with the scripts' exact
  prompt texts, slots, kind labels and workflow names (`reasoning-pipeline`, `classifier-router-graph`), with the
  router resolving through the `routing-rules` connector, and verify that all three validate
- [x] 10.2 Build the reference knowledge-base MCP connector under `harness/connectors/kb_search/` (keyword search
  over a folder of Markdown files, one `search` tool) with a small sample corpus, and verify its unit tests and
  its live tool listing through the registry
- [x] 10.3 Write `harness/reference/classification.yaml` (a label set with an `output_schema` retry),
  `generation.yaml` (with `pii` redaction on the output) and `qa.yaml` (`kb-search` retrieval, then an answer
  step), and verify the "Q&A answers from retrieved context" and "classification rejects an out-of-set label"
  scenarios
- [x] 10.4 Build the parity harness under `backend/tests/harness/parity/` (script runs with faked seams and a
  captured client transport; hosted runs with a `MockTransport` gateway and the real routing connector; a
  normaliser; the span-tuple comparison; explicit assertions for the design.md D12 deviations), and verify that
  it runs green on a trivial chatbot case
- [x] 10.5 Add the chatbot parity cases (single turn; multi-turn session; system prompt with skills), and verify
  that they pass, including the gateway-model deviation and the `same_model()` eligibility assertion
- [x] 10.6 Add the reasoning parity cases (default; with system prompt and skills; with a reference; a failing
  call; and a fallback group passed when declared), and verify that they pass
- [x] 10.7 Add the router parity cases (short-circuit; chatbot hand-off; reasoning hand-off; text-recovered tool
  call; corrective retry; heuristic complexity; unmatched route; missing target), and verify that they pass
- [x] 10.8 Add `make harness-seed` (registers the `routing-rules` and `kb-search` connectors and the reference
  specs as `*-hosted` agents), and verify that it is idempotent on a second run
- [x] 10.9 Verify that `git diff --stat main -- agents/` is empty and that the existing agent tests
  (`test_reference_agents*.py`, `test_classifier_router_agent.py`, `test_routing_mcp.py`, `test_agent_sdk*.py`)
  pass unchanged
- [x] 10.10 Make `same_model()` / `same_family()` ignore LiteLLM's local-provider prefix (design.md D17, found while
  building 10.5), and verify `test_eligibility.py` cases for gateway-reported local models and the chatbot parity
  eligibility assertion

## 11. Frontend

- [x] 11.1 Add the API client types and hooks for the `/api/harness` routes, and verify type-check and lint pass
- [x] 11.2 Add hosted-agent registration (paste or upload YAML, server-side validation with all errors listed
  by path), and verify a component test for the error list and successful creation
- [x] 11.3 Add runtime and kind badges (including the new kinds) to the agents list and agent page, and verify
  that the existing page tests still pass and a hosted badge test passes
- [x] 11.4 Add the agent-page Harness tab: the active spec (read-only YAML), a revision list with states and gate
  results, new revision from an edited spec, stage, unstage, promote and rollback actions, and gate progress.
  Verify component tests for the promotion flow and the failing-gate display
- [x] 11.5 Add the Harness test console (live mode, or test mode against the staged revision; session
  continuity; the output and status shown with links to the turn and run), and verify a component test for
  invoking and rendering each status
- [x] 11.6 Add the run ledger view (filter by traffic type, policy decisions, usage, parent and child
  navigation) and link from turn drill-down to its run and revision, and verify the component tests
- [x] 11.7 Add Settings pages for connectors (CRUD, tool listing) and the org baseline (YAML edit, compliance
  report), plus an audit log view, and verify component tests for each

## 12. Docs and end-to-end verification

- [x] 12.1 Write `harness/README.md` (concepts, spec reference, profiles and drivers, policies, connectors,
  governance lifecycle, parity deviations, seeding, troubleshooting) and add a README section linking it, and
  verify that every reference spec named in it validates
- [ ] 12.2 Add a live smoke test (marked like `test_live_smoke_gateway.py`) that registers the reference router,
  reasoning and chatbot specs against a real gateway, invokes a spam, a simple and a reasoning input, and
  asserts evaluated turns under the correct agents, and verify that it passes locally with Ollama and the
  classifier running
- [ ] 12.3 Run `openspec validate add-config-first-agent-harness --strict`, the full backend and frontend test
  suites and lint, and verify that all pass
