# Proposal: tiered model routing for hosted agents

## Why

Today every model slot of a hosted agent maps to exactly one model. A greeting and a multi-step proof are
answered by the same models at the same cost, so teams must either overpay on easy traffic (pin an Azure
OpenAI model) or under-serve hard traffic (pin a small local model). The harness (`add-config-first-agent-harness`)
already routes by *shape of work* (chatbot vs. reasoning pipeline), and the platform already scores every live
turn and records its models and cost. Combining the two lets each agent spend capability where it pays off - and
lets the platform *measure* that trade-off instead of guessing it.

## What Changes

- **Tiered model slots.** A slot in a `harness/v1` spec MAY declare `low` / `medium` / `high` tiers (each a
  model reference, e.g. `qwen2.5:7b`, `qwen3:8b`, `@azure-main/gpt-5`) plus a tier policy: difficulty
  thresholds and a `default` tier. A plain string slot keeps today's meaning (one fixed model), so every
  existing spec - including the six reference specs and the parity suite - is unchanged.
- **Up-front difficulty signal.** The router driver MAY emit a difficulty score in [0, 1] (from its routing
  call, falling back to the existing heuristic) and passes it to the hand-off target together with the route.
  The router never chooses the child's models (exploration decision "option C").
- **Runtime tier selection by the agent that owns the models.** Each tiered slot maps the received difficulty
  to a tier through its own thresholds; with no signal (direct invocation) it uses its optional estimator step
  or its `default` tier. Every choice is recorded on the call's span (`harness.tier.*`) and in the run ledger.
- **Per-turn cost ceiling and quality floor.** A spec MAY declare `tiering.objective`: a quality floor (target
  evaluation score) and a per-turn cost ceiling (USD). The ceiling is hard and enforced at runtime (a tier
  whose estimated cost would exceed what remains is stepped down before the call); the floor is a target.
- **Learned thresholds, delivered as a draft revision.** A new *tier analysis* combines a **tier sweep**
  (the agent's test suite replayed at every tier, in test mode) with **live observations** (evaluated turns
  grouped by slot x tier x difficulty bucket). It recommends, per slot, the cheapest tier meeting the floor
  within the ceiling; where no tier satisfies both, the ceiling wins and a **floor-unmet finding** is reported.
  Applying a recommendation creates a **draft revision** that goes through the existing stage -> gate -> promote
  flow. Nothing adapts live; there is no exploration traffic.
- **Gateway groups per tier.** Each tier of a slot syncs to its own gateway group `<slug>__<slot>__<tier>`, and
  the agent's scoped key covers all of them.
- **Reference pattern.** New reference specs: a `default-router-agent` (the reference "default agent": router
  emitting difficulty) and tiered chatbot / reasoning targets. The existing reference agents are untouched.
- **UI.** Tier configuration and choices are visible on the hosted agent's Harness and Runs tabs; a new
  Tiering view shows quality/cost per tier, the recommendation and its findings, and "create draft revision".

## Capabilities

### New Capabilities

- `agent-harness-model-tiers`: tiered slot declaration and validation, tier policy, difficulty signal on
  hand-off, runtime tier selection, per-turn cost-ceiling enforcement, tier recording, tier gateway groups.
- `agent-harness-tier-learning`: tier sweep, live tier observations, the floor + ceiling objective, the
  recommendation with floor-unmet findings, and applying it as a draft revision.
- `reference-tiered-agents`: the reference default router and tiered chatbot / reasoning specs, seeded by
  `make harness-seed`.

### Modified Capabilities

- `gateway-model-sync`: adds a requirement that each tier of a tiered slot is synced to its own group and
  covered by the agent's scoped key (no existing requirement changes).

## Impact

- **Depends on** `add-config-first-agent-harness` being archived first: its capabilities
  (`agent-harness-spec`, `-runtime`, `-governance`, ...) are not yet in `openspec/specs/`, so this change adds
  new capabilities rather than modifying those.
- Backend: `app/harness/spec.py` (tiered slot + `tiering` models), `validate.py`, `context.py` /
  `drivers/*` (signal + selection), `runtime.py` (hand-off signal, ceiling), `recorder.py` (attributes),
  `governance.py`, `core/gateway_sync.py` (tier groups), new `app/harness/tiering/` (selection, sweep,
  analysis), new API routes under `/api/harness/agents/{id}/tiering/*`, an additive migration for tier
  sweeps, analyses and the run ledger's tier choices (the ingest event schema and `agent_span` are unchanged).
- Frontend: Harness / Runs tabs, new Tiering view.
- JSON Schema `harness/schema/agent-spec.v1.json` regenerated (additive; still `harness/v1`).
- No change under `agents/`; existing specs, parity cases and reference agents behave exactly as before.
- Cost: a tier sweep calls every tier, including cloud ones - it is user-triggered, budget-capped and shows
  an estimate before it runs.
