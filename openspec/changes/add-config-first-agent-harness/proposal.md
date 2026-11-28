# Proposal

## Why

Every agent in this repo today is a hand-written script (`agents/chatbot.py`, `agents/reasoning_agent.py`,
`agents/classifier_router_agent.py`). Each one carries its own copy of discovery, skill composition, gateway
plumbing and telemetry, and wires its own tools and credentials. Nothing enforces policy, budgets or connector
access at runtime. The platform registers, observes and evaluates agents, but it cannot say what an agent is
allowed to do, run one from a reviewed definition, or stop a bad change before it reaches traffic. To run
production-grade agents for reasoning, classification, Q&A, chat and generation, the platform needs a harness:
agents defined as **configuration**, executed by a **platform-hosted runtime**, with **policies**, **connectors**
and **governance** enforced in one place.

This change adopts the config-first, hosted direction agreed during exploration. Agents are declarative specs run
by a small set of built-in drivers, and code agents (LangGraph and similar) are left to a later change. Its
acceptance bar is concrete: the three existing reference agents must be expressible as specs whose hosted runs
behave the same as the scripts, and the scripts themselves stay untouched.

## What Changes

- **Agent spec (`AgentSpec`, YAML/JSON, `harness/v1`)**: one declarative document per agent covering its
  profile, task-scoped model slots, instructions and skills, a driver with its steps, connectors, policies,
  budgets, an output contract and governance metadata. It is validated against a published JSON Schema and
  against the platform's own state (models, connectors, hand-off targets, org policy).
- **Hosted harness runtime** inside the backend. It executes specs through three built-in drivers:
  `single_shot` (optionally with conversation history), `pipeline` (ordered `llm` and `tool` steps) and `router`
  (classify, then route through a forced tool call, then short-circuit or hand off). Every model call goes
  through the shared LLM gateway with an automatically minted, scoped virtual key. The agent never holds a
  credential.
- **Telemetry parity by construction**: hosted turns enter the existing ingest pipeline with the same
  `turn.start`/`turn.end` contract and the same OpenTelemetry span shape the SDK produces. Live evaluation,
  monitoring, attention lists, export and Tempo views work unchanged.
- **Policy engine** with six hook points (input, pre-model, post-model, pre-tool, post-tool, output). It ships
  built-in deterministic policies (input length, pattern guard, PII redaction or blocking, output schema) and
  per-turn budgets (LLM calls, tool calls, tokens, cost, wall-clock time, hand-off depth). An **org baseline
  policy** layers above every agent: deny overrides, required policies cannot be removed, and caps cannot be
  exceeded.
- **Connector registry**: platform-registered MCP connectors (stdio or streamable HTTP) with tool allowlists and
  credentials given only as environment-variable references. An agent reaches a tool only through a connector
  its spec names and the org allows, and the runtime is the single chokepoint.
- **Governance**: immutable, content-hashed spec revisions; a draft, staged, active and retired lifecycle;
  staging that syncs candidate gateway groups so a draft can be tested on its own models; an optional
  **evaluation gate** on promotion that replays a test suite against the candidate and requires a minimum
  reference-correctness pass rate; one-step rollback; a run ledger recording every policy decision; and an
  audit log of every control-plane mutation. The existing pause/resume is the kill switch.
- **Agent registry**: a new `runtime` mode (`external`, as today, or `hosted`), three new agent kinds
  (`classification`, `qa`, `generation`), and hosted agents whose declared models and hand-off targets are
  derived from their active spec revision.
- **Gateway sync**: scoped virtual-key minting extends from playground-eligible agents to hosted agents too.
- **Reference specs and a parity suite**: `harness/reference/` ships spec equivalents of the chatbot, reasoning
  and classifier-router agents, plus classification, generation and Q&A examples (with a tiny reference
  knowledge-base MCP connector). Golden parity tests drive each script and its spec against the same fakes and
  assert equal turn events, span sequences, outputs and failure behaviour.
- **UI**: hosted-agent registration from a spec, and a Harness tab on the agent page covering the spec, its
  revisions, staging, gate results, promote and rollback, a test console, the run ledger and the audit trail.
- **Explicitly unchanged**: `agents/` (all three scripts, `eval_agent_sdk`, `routing_mcp`, `catalog.yaml`), the
  playground spawn path and the ingest wire contract. The existing `routing_mcp` server is *reused as a
  registered connector*, without modification.

## Capabilities

### New Capabilities
- `agent-harness-spec`: the declarative agent spec: its schema, profiles, model slots, driver configuration,
  validation rules and published JSON Schema.
- `agent-harness-runtime`: hosted execution of specs: the invocation API, the three drivers, gateway-only model
  access, session history, concurrency, hand-offs between hosted agents, failure semantics and telemetry parity
  with the SDK contract.
- `agent-harness-policies`: hook points, built-in policy types, budgets, the org baseline policy, layering and
  deny-override semantics, and policy-decision recording.
- `agent-harness-connectors`: the connector registry (MCP stdio and HTTP), tool allowlists, environment-reference
  credentials, and runtime-mediated tool invocation.
- `agent-harness-governance`: spec revisions and their lifecycle, staging with candidate gateway groups,
  eval-gated promotion, rollback, the run ledger and the audit log.
- `reference-harness-agents`: shipped reference specs equivalent to the three script agents plus the
  classification, generation and Q&A examples, the reference knowledge-base connector, and the golden
  behavioural-parity suite.

### Modified Capabilities
- `agent-registry`: registration gains a `runtime` mode and the kinds `classification`, `qa` and `generation`.
  Hosted agents are registered from a spec, derive their declared models and hand-off targets from the active
  revision, cannot be marked playground-eligible, and are covered by pause (invocations rejected) and by delete
  (revisions and runs removed).
- `gateway-model-sync`: scoped virtual-key minting and re-minting applies to hosted agents as well as
  playground-eligible ones, and covers a hosted agent's staged candidate groups.

## Impact

- **Backend**: new package `backend/app/harness/` (spec schema, validator, runtime, drivers, model client,
  policy engine, connector client, recorder, gate runner) and new router `backend/app/api/harness.py`.
  `backend/app/api/ingest.py` is refactored so the HTTP route and the in-process recorder share one
  event-application function, with no change to wire behaviour. `app/models.py`, `app/schemas.py`
  (`AgentKind`), `app/repo.py`, `app/core/gateway_sync.py` (key minting for hosted agents, candidate groups) and
  the built-in rubrics for the new kinds are extended.
- **Database**: one Alembic migration adding `agent.runtime` and `agent.active_revision_id`, plus the tables
  `agent_spec_revision`, `harness_connector`, `harness_org_policy`, `harness_run` and `harness_audit_event`.
- **Dependencies**: `mcp` (pinned to the version `agents/requirements.txt` already uses) and `jsonschema` are
  added to the backend. No change to `agents/requirements.txt`.
- **Configuration**: hosted agents require `EVAL_GATEWAY_URL`, the gateway admin credential and
  `EVAL_SECRET_KEY` (for the stored scoped key), all of which already exist.
- **Frontend**: hosted-agent registration, the agent-page Harness tab, and kind/runtime badges on the agents
  list.
- **Repo layout**: new top-level `harness/` holding the reference specs, the default org baseline, the generated
  JSON Schema and the reference knowledge-base connector.
- **Not affected**: `agents/**`, the playground spawn path, the ingest event schema, benchmark runs, and live
  evaluation's own logic.
