# Tasks

## 0. Prerequisite

- [ ] 0.1 Archive `add-config-first-agent-harness` (`/opsx:archive`) so its capabilities exist under
  `openspec/specs/`, and verify `openspec validate add-tiered-model-routing --strict` passes afterwards

## 1. Spec model and validation

- [x] 1.1 Add `TieredSlot` (`tiers`, `default`, `thresholds`) to the slot union and an optional `tiering` section
  (`objective.quality_floor`, `objective.max_cost_per_turn_usd`, `estimator.model`, `expected_completion_tokens`)
  to `app/harness/spec.py` (design D1); verify with unit tests that the YAML example in D1 parses and that an
  untiered reference spec's `normalized()` output and content hash are byte-identical to before
- [x] 1.2 Add the structural checks: two or more tiers, `default` declared, thresholds non-decreasing in (0, 1]
  and one per adjacent tier pair, `__` reserved in slot names, `tiering` rejected without a tiered slot,
  `estimator.model` must name an untiered slot; verify each rule has a test asserting its error path
  (e.g. `models.reasoning.thresholds`)
- [x] 1.3 Flatten tiers in `AgentSpec.declared_models()` to `<slot>__<tier>` keys (D2) and run every existing
  per-model platform check (provider registered, acks, org `allowed_providers` by data classification) per tier;
  verify the "Azure tier forbidden for confidential" scenario from the spec as a test
- [x] 1.4 Add `max_cost_per_turn_usd` to the org baseline's `BudgetCaps` and fold it into the effective ceiling;
  verify the "org cap bounds the spec's ceiling" scenario as a test
- [x] 1.5 Regenerate `harness/schema/agent-spec.v1.json` with `make harness-schema` and verify the JSON Schema test
  and the reference-spec schema tests pass (the schema stays `harness/v1`, additive only)

## 2. Gateway groups and keys

- [x] 2.1 Verify, and adjust `core/gateway_sync.py` where needed, so that `<slot>__<tier>` keys sync to
  `<slug>__<slot>__<tier>`, staged tiers to `<slug>__candidate__<slot>__<tier>`, fallbacks to their own groups, and
  the scoped key covers all of them; verify the "three tiers, three groups, one key" scenario with the mock gateway
- [x] 2.2 Verify that promoting a revision without a tier deletes that tier's groups and drops it from the re-minted
  key; covered by a test of the "tier removed on promotion" scenario

## 3. Difficulty signal

- [x] 3.1 Add `RouterDriver.emit_difficulty` (default false); when true, add the optional `difficulty` property to
  the forced tool schema, read it from the routing call, strip it before the connector call, and record score and
  source on the `routing` span (D3); verify with router-driver tests, including that the routing connector never
  receives `difficulty`
- [x] 3.2 Implement `heuristic_difficulty()` with the ranges in D3 and the fallback for a missing or out-of-range
  value; verify with table-driven tests that `simple` inputs score in [0.1, 0.4] and `reasoning` inputs in
  [0.55, 0.9]
- [x] 3.3 Carry the signal through `RunContext.handoff(kind, signal)` into the child invocation (D4); verify the
  "signal reaches the child" scenario end to end with fakes (child run ledger shows difficulty 0.62, source
  `router`)
- [x] 3.4 Implement the optional estimator call (fixed platform prompt, `kind: estimate_difficulty`) used only when
  no signal is received; verify that a received signal skips it and that direct invocation without an estimator
  makes no extra call
- [x] 3.5 Run the full existing parity suite and verify all 21 cases pass unchanged with `emit_difficulty` off

## 4. Tier selection and ceiling

- [x] 4.1 Implement tier selection in `RunContext.chat` for tiered slots (threshold rule, unreachable tiers,
  `default` without difficulty, untiered slots untouched); verify the spec's "difficulty maps to tiers",
  "threshold of 1", "direct invocation uses default" and "slots choose independently" scenarios as tests
- [x] 4.2 Implement the pre-call cost estimate (prompt chars / 4, p90 completion history or
  `expected_completion_tokens`, `core/cost.py` pricing) and step-down to a lower tier, ending `budget_exceeded`
  when none fits (D5); verify the "expensive tier is stepped down" and "nothing fits" scenarios, and that the
  existing post-call cost check still ends a turn whose actual cost exceeds `max_cost_usd`
- [x] 4.3 Accept `force_tier` / `force_difficulty` on test-mode invocations and reject them on live ones; verify
  both spec scenarios through the API
- [x] 4.4 Use candidate tier groups when invoking a staged revision; verify a staged tiered revision calls
  `<slug>__candidate__<slot>__<tier>`

## 5. Recording

- [x] 5.1 Add migration 0021 (`harness_run.tier_choices`, `harness_tier_sweep`, `harness_tier_sweep_case`,
  `harness_tier_analysis`) with a full downgrade (D13); verify with an upgrade/downgrade test in the style of
  `test_harness_migration.py`
- [x] 5.2 Record `harness.tier.*` span attributes and `tier_choices` entries for every tiered call (D6); verify the
  "tiered call is fully described" scenario, and that recorded ingest events of an untiered agent are identical
  to before

## 6. Tier sweep

- [x] 6.1 Implement the cost estimate for a (revision, suite) pair and `POST /tiering/estimate`; verify it reports the
  call count and per-tier cost with no runs created
- [x] 6.2 Implement the sweep job (case x tier, test mode, forced tier, budget meter across the sweep, refusal when the
  estimate exceeds `confirm_budget_usd`) on the gate's background path (D7); verify the "sweep over three tiers"
  and "estimate is shown and enforced" scenarios, and that no live turn or revision changes
- [x] 6.3 Implement hybrid scoring (deterministic `score_case` first, judge with the agent's evaluators and rubric
  otherwise, same-model evaluators excluded, method recorded); verify a mixed suite records both methods and an
  unscorable case is `unscored`
- [x] 6.4 Implement per-case difficulty resolution (case config, then a difficulty-emitting router in a routing-only
  test mode, then the agent's estimator, else reject); verify each source and the rejection message

## 7. Analysis and apply

- [x] 7.1 Implement live observations (live runs joined to their latest evaluation through `tier_choices`; cell counts;
  `insufficient` below `min_live_observations`) (D8); verify both live-observation scenarios from the spec
- [x] 7.2 Implement the analysis (5 buckets, `min_sweep_cases`, cheapest feasible tier, best within ceiling plus a
  floor-unmet finding, monotone smoothing, thresholds at bucket edges, default from median difficulty) (D9);
  verify the "cheapest passing tier" and "floor miss is reported" scenarios and a smoothing case with
  table-driven tests
- [x] 7.3 Implement `POST /tiering/analyses/{id}/apply` creating a draft revision that differs only in thresholds and
  defaults, audited as `tiering.apply` (D10); verify the "applying creates a draft only" and "live behaviour changes
  only on promotion" scenarios
- [x] 7.4 Add the remaining tiering routes (D12) and verify each with API tests, including 404/409/422 cases

## 8. Frontend

- [x] 8.1 Add types and hooks for tiered slots, tier choices, sweeps and analyses in `src/api/harness.ts`; verify
  with `tsc`
- [x] 8.2 Render tiered slots on the Harness tab and tier chips (with step-downs) on Runs; verify with vitest
- [x] 8.3 Add the Tiering tab (estimate, start sweep with budget confirmation, progress, bucket x tier heatmap with
  floor and ceiling, findings first, "create draft revision"); verify with vitest using mocked API responses
- [x] 8.4 Add a tier filter to a hosted agent's quality view; verify with vitest

## 9. Reference pattern

- [x] 9.1 Write `harness/reference/default-router.yaml`, `chatbot-tiered.yaml` and `reasoning-tiered.yaml` (D11) and
  verify they validate against the published schema in `test_reference_examples.py`
- [x] 9.2 Extend `seed.py` to register them, dropping the `high` tier and its threshold with a printed note when the
  `azure-openai` provider is not registered; verify seeding twice against a scratch DB is idempotent and that the
  six existing reference agents are unchanged
- [x] 9.3 Add a test that the default router sends a short factual question to `chatbot-tiered` with a low difficulty
  and a multi-step maths problem to `reasoning-tiered` with a high difficulty (fakes), each choosing its own tier

## 10. Docs and verification

- [x] 10.1 Document tiers, the difficulty signal, the ceiling, sweeps and analyses in `harness/README.md`, with the
  Azure setup steps for the `high` tier; verify the README's YAML examples validate (doc test)
- [x] 10.2 Verify `git diff --stat main -- agents/` is empty and the existing 155 agent tests pass
- [x] 10.3 Run the full backend suite, ruff, the frontend tests, `tsc`, eslint and
  `openspec validate add-tiered-model-routing --strict`, and verify all pass
