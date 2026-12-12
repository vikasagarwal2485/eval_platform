# Design: tiered model routing for hosted agents

## Context

See proposal.md for motivation. The relevant current state (all from `add-config-first-agent-harness`, which must
be archived before this change is applied):

- **Slots are fixed.** `AgentSpec.models` is `dict[slot, str | DeclaredModelSpec]`.
  - `AgentSpec.declared_models()` copies it into `Agent.declared_models`, the registry field that eligibility,
    provider acks and gateway sync all read.
  - Each key becomes the gateway group `<slug>__<key>`, plus `<slug>__candidate__<key>` for a staged revision.
- **The router driver** (`drivers/router.py`):
  - It defines the forced `resolve_route` tool schema itself (`resolve_route_tool_schema`); the MCP server never
    sees it.
  - It merges the routing call's `complexity` (`simple|reasoning`) or `heuristic_complexity()` into the
    classification.
  - It hands off through `RunContext.handoff(kind)`, which passes only `(kind, input)`.
- **Budgets** are per run (`BudgetMeter`): checked before every call and checked again for tokens and cost after
  it. Org `BudgetCaps` bound the spec's limits.
- **Gate** (`gate.py`) replays a suite in test mode and scores each case deterministically (`score_case`). Open-ended
  cases come back `unscored`.
- **Live evaluation** scores a turn's output with the agent's evaluators and rubric, giving
  `TurnEvaluation.value` in [0, 1].
- **Recording:**
  - Turns carry `models` and `cost`.
  - Spans carry the concrete `model`.
  - The run ledger (`HarnessRun`) keeps spans as JSON.
  - The ingest event schema is shared with the external SDK and must not change.
- **Org baseline** `allowed_providers[data_classification]` already gates every declared model at validation.
- **Pricing:** `core/cost.py` prices models from `data/model_pricing.yaml`, and local models cost $0.

## Goals / Non-Goals

**Goals:**
- Tiers are opt-in per slot. An untiered spec hashes, validates and runs byte-for-byte as before, so every parity
  case holds.
- Tier choice is deterministic for a given (revision, difficulty, remaining ceiling), so it can be replayed in the
  gate and in sweeps.
- Learning never changes a running agent. It ends in a draft revision.

**Non-Goals:**
- Exploration traffic or bandit-style online adaptation (exploration decision).
- Per-period (monthly) budgets. Only a per-turn ceiling is in scope.
- The router choosing or constraining a child's models (decision C).
- Escalation cascades (try low, retry higher on a failed check). They are a possible later change; the recording
  added here would measure them too.
- A trained difficulty classifier. Difficulty comes from the routing call and the heuristic.

## Decisions

### D1: Spec shape. A slot is a model or a tier table; `tiering` holds the objective and estimator

```yaml
models:
  classification: qwen2.5:0.5b              # untiered: unchanged meaning
  reasoning:
    tiers:
      low:    qwen2.5:7b
      medium: qwen3:8b
      high:   { model: '@azure-main/gpt-5', fallback: qwen3:8b }
    default: medium
    thresholds: [0.35, 0.75]                # low < 0.35 <= medium < 0.75 <= high
tiering:
  objective: { quality_floor: 0.80, max_cost_per_turn_usd: 0.02 }
  estimator: { model: classification }      # optional; used only when no difficulty is received
  expected_completion_tokens: 512           # optional; ceiling estimate when there is no history (D5)
```

- **Modelling:** the slot value is a discriminated union `str | DeclaredModelSpec | TieredSlot`, distinguished by
  the `tiers` key. `tiering` is optional, and rejected when no slot is tiered.
- **Reserved names:** `__` is reserved in slot names, so tier keys and group names cannot collide.
- **Why thresholds per slot, not per agent:** a pipeline's `plan` and `verify` may need `high` at a lower
  difficulty than `solve`. Learned thresholds (D9) are per slot for the same reason.
- **Alternative rejected: named tier profiles shared across agents.** Easier to edit centrally, but it breaks "a
  revision is self-contained and immutable".

### D2: `declared_models` flattens tiers to `<slot>__<tier>` keys

- **Mapping:** `declared_models()` emits `reasoning__low`, `reasoning__medium` and `reasoning__high` for a tiered
  slot, and the slot name unchanged for an untiered one.
- **Everything downstream works unmodified:**
  - Gateway sync derives `<slug>__reasoning__high`, so the `gateway-model-sync` delta is mostly naming.
  - Candidate groups become `<slug>__candidate__reasoning__high`.
  - Provider acks see every tier model.
  - Eligibility sees every tier model.
  - The baseline's provider-by-data-classification check sees every tier model.
  - The validation path for each tier is `models.reasoning.tiers.high`, so issues point at the YAML line.
- **Alternative rejected: nesting tiers inside `declared_models`.** Every consumer of `declared_models` (registry,
  eligibility, sync, frontend) would have to change, for no behavioural gain.

### D3: Difficulty from the router: one extra optional tool argument, not an extra call

- **The new flag:** `RouterDriver.emit_difficulty: bool = False`.
- **When true:**
  - `resolve_route_tool_schema` adds an optional `difficulty` number in [0, 1] with a short rubric in its
    description.
  - The router reads it from the same forced call it already makes.
  - The value is stripped before the connector call, so the unmodified `routing_mcp` server never sees it.
  - Missing or out-of-range values fall back to `heuristic_difficulty()`: a deterministic score from the existing
    heuristic features (length, question count, maths expression, reasoning cues). `simple` inputs land in
    [0.1, 0.4] and `reasoning` inputs in [0.55, 0.9].
  - The score and its source go on the `routing` span and the run ledger.
- **When false** (all existing specs), the schema and messages are byte-identical, so the parity cases are
  unaffected.
- **Alternative rejected: a separate difficulty call.** Adds a call and its latency to every routed turn, and adds
  a model slot to the router.
- **Alternative rejected: deriving difficulty from `complexity` alone.** Only two values, so nothing to learn
  thresholds over.

### D4: A difficulty signal travels on the hand-off; selection happens in `RunContext.chat`

- **Carrying it:**
  - `RunContext.handoff(kind, signal=None)` passes the signal to `handoff_fn`.
  - The runtime's child invocation receives `difficulty` and `difficulty_source="router"`.
  - `invoke()` gains internal parameters `difficulty`, `force_tier` and `force_difficulty`.
  - The two `force_*` parameters are exposed on the API only in test mode; live mode rejects them (spec).
- **Resolving it, before the driver runs:**
  1. A received signal wins.
  2. Otherwise, if `tiering.estimator` is set and the spec has tiered slots, one estimator call on that
     (untiered) slot rates the input with a fixed platform prompt, recorded as `kind: estimate_difficulty`.
  3. Otherwise there is no difficulty, and each slot's `default` applies.
- **Selecting:** `RunContext.chat(slot, ...)` looks the slot up. For a tiered slot it selects the tier (spec rule),
  applies the ceiling (D5), and calls group `<slug>__<slot>__<tier>`, or the candidate equivalent.
- **No driver changes:** drivers still name slots, never tiers. The pipeline, single-shot and router drivers need
  no tier logic, which is what keeps this change small.
- **Alternative rejected: a per-step tier override in pipeline YAML.** It duplicates what the thresholds express,
  and the learning loop could not tune it.

### D5: Per-turn ceiling, estimated before each tiered call

- **The remaining amount:** `ceiling_remaining = effective_ceiling - meter.cost_so_far`, where `effective_ceiling` is
  the minimum of the spec ceiling, the org `BudgetCaps.max_cost_per_turn_usd` (new) and the run's `max_cost_usd`.
- **The estimate:**
  - Prompt tokens: the request's characters / 4, or the gateway's token count when exposed later.
  - Completion tokens: the p90 completion tokens of this agent, slot and tier over its last 200 recorded calls.
    Below 20 calls, `expected_completion_tokens` (default 512) is used instead.
  - Pricing comes from `core/cost.py`.
- **Step-down:** to the next lower declared tier while the estimate exceeds what remains. If none fits, the run
  ends `budget_exceeded` (spec).
- **After the call:** the existing post-call cost check still applies unchanged. If an estimate was too low and
  actual spend crosses `max_cost_usd`, the turn ends as it does today.
- **Why this estimator:** history-based p90 is cheap and deterministic per revision. Local tiers price at $0, so a
  step-down always has somewhere to land when a local tier exists.
- **Alternative rejected: estimating from the model's maximum output tokens.** Far too pessimistic; it would
  always step down from cloud tiers.

### D6: Tier choices are recorded in additive span attributes and a ledger column, not in the ingest schema

- **Span attributes:** `harness.tier.slot`, `.selected`, `.used`, `.difficulty`, `.difficulty_source`
  (`router|estimator|default|forced`) and `.stepdown_reason`. They go on the OTel span and the ledger's span JSON.
- **Ledger column:** `HarnessRun.tier_choices` (JSON, new) holds one entry per tiered call, `{span_id, slot,
  selected, used, difficulty, source, stepdown_reason, model}`, so the analysis does not have to parse spans.
- **Why not the ingest schema:** it is shared with external SDK agents and versioned by them. Tier data is
  harness-only and joins to live evaluations through `HarnessRun.turn_id`.

### D7: Tier sweep reuses the gate's replay loop with a forced tier and a hybrid scorer

- **What it is:** a background job (the same `spawn` and `bind_loop` path as gates). It runs over
  `(case x tier)` in test mode with `force_tier`, using the selected revision's candidate groups when it is staged
  and the primary groups when it is active.
- **Scoring:**
  - `score_case` when the case is deterministically scorable.
  - Otherwise the live-evaluation scorer (the agent's evaluators and rubric) is called directly on the output,
    with no `TurnEvaluation` row because test runs are not live turns.
  - An evaluator that is `same_model` as the tier's model is excluded per case, as live does. If none remains,
    the case is `unscored`.
  - The method is recorded as `deterministic` or `judge`.
- **Difficulty per case,** in order of precedence (needed for bucketing):
  1. A per-case `difficulty` in the case config.
  2. The difficulty-emitting router that lists this agent as a hand-off target, run in a new routing-only test
     mode that stops after the routing call.
  3. The agent's own estimator.
  - If none applies, the sweep is rejected with a clear message.
- **Cost guard:** before starting, the job estimates the cost per tier (D5 estimator x cases) and requires
  `confirm_budget_usd` greater than or equal to the estimate. Spend is enforced as a run-level meter across the
  sweep.
- **Alternative rejected: deterministic-only scoring.** Chatbot suites would be almost entirely unscored, and
  tiers matter most for open-ended answers.

### D8: Live observations come from evaluated hosted turns, joined through the ledger

- **The join:** live `HarnessRun` (traffic `live`) to `AgentTurn` to the latest `TurnEvaluation.value`. The run
  supplies `tier_choices`, so each observation is (slot, used tier, difficulty bucket, score, cost).
- **Minimums:** a cell needs at least `min_live_observations` (default 10) to count.
- **Use:** live data never changes a recommendation (spec). It produces live-divergence findings and supplies
  per-tier cost once there is enough of it.
- **Why this split:** sweep cells compare tiers on identical inputs. Live cells are confounded by routing (hard
  inputs only ever reach `high`), so they can confirm or warn but not choose.

### D9: Analysis: fixed buckets, cheapest feasible tier, monotone smoothing, thresholds at bucket edges

1. **Buckets:** 5 equal-width difficulty buckets over [0, 1].
2. **Per slot, bucket and tier:** the sweep's mean score, mean per-turn cost and n. A bucket with fewer than
   `min_sweep_cases` (default 3) is `insufficient` and inherits its lower neighbour's choice, noted.
3. **Choice per bucket:** the cheapest tier with score at or above the floor and cost at or below the ceiling.
   If none qualifies, the best-scoring tier within the ceiling, plus a **floor-unmet** finding (spec).
4. **Monotone smoothing:** choices are made non-decreasing in difficulty (running max). Each raised bucket gets a
   `smoothed` note, so tier never goes down as difficulty goes up.
5. **Thresholds:** the lower edge of the first bucket assigned to each next tier, or `1.0` when a tier is never
   chosen (D1 allows this).
6. **Default tier:** the choice for the bucket that contains the median live difficulty, or the median sweep
   difficulty when there are too few live turns.
7. **Output:** a stored `HarnessTierAnalysis` with the matrix, the per-slot recommendations, the findings and
   the source revision.
8. **Why this method:** fixed, explainable and deterministic. A reviewer can check any cell by hand, which
   matters more than statistical sophistication because a human approves the draft.

### D10: Applying creates a draft through `governance.create_revision`

- **The new revision** copies the source revision's spec and replaces only `thresholds` and `default` of each
  recommended slot. It is created with the note `tiering analysis <id>` and audited as `tiering.apply` with the
  findings.
- **The rest of the flow is unchanged:** stage, gate and promote. A gate configured on the agent re-checks the
  new thresholds before they go live.

### D11: Reference pattern and Azure

- **New specs:** `harness/reference/default-router.yaml` (`emit_difficulty: true`, hand-off targets
  `chatbot-tiered` and `reasoning-tiered`), `chatbot-tiered.yaml` and `reasoning-tiered.yaml`.
- **Tiers (all local, the operator's model plan):**
  - `chatbot-tiered` (`default` slot): `low` `qwen2.5:0.5b`, `medium` `qwen3:8b`, `high` `gemma4:e4b`, with
    thresholds `[0.35, 0.75]`.
  - `reasoning-tiered` (`reasoning` slot, used by plan and verify): `low` `qwen2.5:0.5b`, `medium` `qwen3:8b`, `high`
    `gemma4:e4b`, with thresholds `[0.3, 0.7]`. `generation` (solve) is `qwen3:8b` and `classification` is
    `qwen2.5:0.5b`, both untiered.
  - The first version named `qwen2.5:7b` and an Azure `gpt-5` `high` tier. The `7b` model was not installed in Ollama,
    which validation cannot detect, so a hand-off failed live when that tier was first selected.
- **Cloud tiers:** seeding keeps the generic rule that a tier on `azure-openai` is left out, with a note, while the
  provider is unregistered or unacknowledged. A cloud tier is added by revision. The rest of seeding stays
  idempotent.
- The six existing reference specs and `agents/` are not touched.

### D12: API surface (under `/api/harness/agents/{id}`)

- `POST /invoke` accepts `force_tier` and `force_difficulty` in test mode only.
- `POST /tiering/sweeps` with `{revision, suite, categories?, confirm_budget_usd}` returns 202 and a sweep id.
  `GET /tiering/sweeps` and `GET /tiering/sweeps/{sid}` report status, progress and the matrix.
- `POST /tiering/estimate` with `{revision, suite}` returns the call count and the cost per tier, with no side
  effects.
- `POST /tiering/analyses` with `{sweep_id}` returns an analysis. `GET /tiering/analyses/{aid}` reads it.
- `POST /tiering/analyses/{aid}/apply` returns `{revision}`, a draft.

### D13: Data model (migration 0021, additive)

- `harness_run.tier_choices` JSON, nullable.
- `harness_tier_sweep`: id, agent_id, revision_number, suite_id, status, budget_usd, spent_usd, estimate (JSON),
  created_by and timestamps.
- `harness_tier_sweep_case`: sweep_id, case_id, tier, run_id, score, method, cost, latency_ms, difficulty and
  difficulty_source.
- `harness_tier_analysis`: id, agent_id, sweep_id, source_revision, matrix (JSON), recommendations (JSON),
  findings (JSON), applied_revision (nullable) and created_by and timestamps.
- `BudgetCaps.max_cost_per_turn_usd` lives in the versioned org-baseline YAML, so it needs no column.

### D14: UI

- **Harness tab:** a tiered slot renders as a table of tier, model, threshold range and default.
- **Runs tab:** each LLM span shows a tier chip (`medium <- high, cost_ceiling`).
- **New Tiering tab:**
  - Estimate, then start a sweep.
  - A per-slot heatmap of bucket x tier with score and cost, with floor and ceiling lines.
  - The recommendation, with findings listed first.
  - "Create draft revision", which links to the new draft on the Harness tab.

### D15: As-built notes (found during implementation)

1. **Ceiling estimate for cloud tiers (D5).**
   - Pricing is keyed by the model a provider reports, not by an `@provider/deployment` reference, and an Azure
     deployment name can be anything.
   - So the history-based estimate prices the model the gateway actually reported for that tier's past calls.
   - Without enough history, the estimate tries the reference's model name.
   - An unpriced cloud tier's estimate is *unknown*: it is never stepped down before the call. The post-call
     `max_cost_usd` check still applies, and the call's measured cost becomes history.
2. **Case difficulty for sweeps (D7).**
   - The suite authoring format (`CaseIn`) forbids unknown fields and has no difficulty field.
   - A case states its difficulty with a `difficulty:<0-1>` tag instead (a config value is also read). The
     test-suites format is unchanged.
3. **Rating cases (D7).** `invoke(..., difficulty_only=True)`, non-live only, stops a router after its routing call
   (no rules lookup, no hand-off), and a tiered agent after its estimator. The measured value is reported on
   `InvokeResult.difficulty_signal`, which is not part of the API response.
4. **Several tiered slots (D7).** A sweep forces the same tier on every tiered slot at once. The analysis attributes
   each run's score to the tier each slot actually used (its `tier_choices`), so recommendations for several slots
   are joint, not independent.
5. **Sweep runs are recorded as a new non-live traffic type, `sweep`.** A failed run on a case without an expected
   answer is scored 0 with method `run_failed`. A sweep stops, with status `stopped`, once non-zero spend reaches the
   confirmed budget.
6. **Ledger columns (D13).** `harness_run` also gets `difficulty` and `difficulty_source`, so live observations can be
   bucketed for every live run, including ones that made no tiered call. `harness_tier_sweep` also stores `total`
   and `completed` for progress. `harness_tier_analysis` also stores the `objective` and `live` summary it was
   computed from.
7. **Seeding with Azure (D11).** Seeding never acknowledges data sharing on the operator's behalf. When
   `azure-openai` is registered but not acknowledged for a tiered reference agent, its `high` tiers are left out,
   exactly as when the provider is not registered, and the note says how to add them.
8. **Quality filter (D14).** `GET /api/agents/{id}/summary` takes an optional `tier`, which narrows the figures to
   live turns in which any tiered slot used that tier. It is additive: without `tier`, nothing changes.
9. **`RunContext.chat` checks `before_llm_call` and `pre_model` policies before selecting a tier,** so the estimate
   prices the messages actually sent (after any redaction).

## Risks / Trade-offs

- **Small models rate difficulty poorly.** Mitigation: thresholds are learned against whatever scale the router
  actually produces, so calibration matters less than consistency. The reference router pins
  `temperature: 0` on its routing slot.
- **Sweep cost on cloud tiers.** Mitigation: a mandatory estimate, a confirmed budget and in-sweep enforcement.
  `categories` can sweep only part of a suite.
- **Judge-scored sweep cases inherit judge bias**, for example a judge favouring long answers from larger models.
  Mitigation: the scoring method is shown for each cell, deterministic cases are preferred, and same-model
  evaluators are excluded.
- **Small suites give noisy cells.** Mitigation: `min_sweep_cases`, `insufficient` marking and showing n in
  every cell. A human approves the draft.
- **The ceiling estimate can be too low.** Mitigation: p90 rather than mean history. The existing post-call
  `max_cost_usd` check remains the hard backstop. Step-downs are recorded, so frequent ones show up in the
  analysis.
- **Mixed models make an agent's live quality harder to read.** Mitigation: the Tiering tab breaks quality down by
  tier. The agent's quality tab gains a tier filter (task 8.4).
- **Parity regression from touching `RunContext.chat` and the router.** Mitigation: tier logic only runs for tiered
  slots and with `emit_difficulty: true`. The full existing parity suite runs unchanged as a gate on this change.

## Migration Plan

1. Archive `add-config-first-agent-harness`, so its capabilities exist in `openspec/specs/`.
2. Ship migration 0021 (additive) and the code. Existing agents are unaffected because no spec is tiered.
3. Run `make harness-seed` to add the three tiered reference agents.

**Rollback:**
- Per agent, roll back to an untiered revision. Its tier groups are deleted on promotion of the untiered
  revision (gateway-model-sync delta).
- Platform-wide, downgrade 0021. Tiered specs then fail to load, so roll those agents back first.

## Open Questions

- Default bucket count (5), `min_sweep_cases` (3) and `min_live_observations` (10) are starting points. They can be
  tuned after the first real sweeps without changing specs or tasks.
