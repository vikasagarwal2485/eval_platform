# Tasks

## 0. Prerequisites

- [ ] 0.1 Archive `add-config-first-agent-harness` and `add-tiered-model-routing` (`/opsx:archive`), and verify
  `openspec validate add-harness-task-catalog --strict` still passes afterwards

## 1. The catalog document

- [x] 1.1 Implement the `TaskCatalog` Pydantic models (guards, intents with domains, default, difficulty bands,
  overrides, signal maps; `extra="forbid"`) in `app/harness/catalog/model.py`. Verify that the D1 example parses
  with a unit test
- [x] 1.2 Implement catalog validation (duplicate ids; bands contiguous, non-overlapping and covering [0, 1];
  signal maps, overrides and domains referencing declared ids; target kinds present). Verify each of the spec's
  validation scenarios as tests asserting the error path
- [x] 1.3 Write `harness/catalog/tasks.yaml` (design D1) and add its JSON Schema to `make harness-schema`
  (`harness/schema/task-catalog.v1.json`). Verify the shipped catalog validates against both the models and the
  schema, and that the schema-staleness test covers it

## 2. Storage, versioning and impact

- [x] 2.1 Add migration 0022 (`harness_task_catalog`; `harness_run.routing_signal`, `route_intent`,
  `route_domain`) with a full downgrade. Verify with an upgrade/downgrade test and the model/migration drift test
- [x] 2.2 Implement the catalog store: `ensure_catalog_seeded` at app start, `current`, versions, and save (no-op
  on an unchanged hash, next version plus the `catalog.update` audit event otherwise). Verify the "editing creates a
  version" scenario, the no-op save, and seeding idempotency
- [x] 2.3 Implement the impact report (D2, D7 coverage over every hosted catalog router) and refuse a save with
  impact unless `accept_impact`. Verify the "change that strands a router" scenario

## 3. Router spec and validation

- [x] 3.1 Add `CatalogRules`, `kind_map` and `shadow_classifier` to `RouterDriver`, make `routing` optional in
  catalog mode, and keep new fields out of the normalised form at their defaults (D4). Verify every existing
  reference spec hashes exactly as before
- [x] 3.2 Validation in catalog mode: unknown catalog; classifier and shadow slots may be custom-kind or chat
  models; kind coverage after `kind_map` (D7); the shadow slot declared and counted as used; `routing` still required
  for inline and connector rules. Verify the "missing hand-off kind" scenario and each rule's error path

## 4. Signal production

- [x] 4.1 Implement deterministic prompt and schema generation from a catalog (`catalog/prompts.py`: the
  `classify_request` and `route_request` tools, instructions, prompt hash) (D6). Verify with snapshot tests that the
  same catalog yields byte-identical output and that enums equal the catalog's ids
- [x] 4.2 Implement the custom-kind path: `/classify` results translated through `signals`, `min_confidence`
  discards, unmapped heads, and domains kept only for intents that declare them (D1, D5). Verify the "local
  classifier with routing-call completion" and "low-confidence result" scenarios with the fake classifier
- [x] 4.3 Implement the chat-model classifier path: one forced `classify_request` call through `ctx.chat`, with
  enum-checked fields and an LLM span of kind `classify`. Verify the "chat-model classifier provides every
  dimension" scenario, and that an off-enum value is treated as missing
- [x] 4.4 Implement completion by the routing call (only missing fields), with the existing retry and text-recovery
  behaviour, and the heuristic fallback for difficulty. Verify that no routing call is made when the classifier
  supplied everything, and that the heuristic is used when the routing call omits difficulty

## 5. Resolution and hand-off

- [x] 5.1 Implement resolution (guards in order, intent, override by band, `kind_map`, default) as a pure function
  and wire it into the router driver as catalog rules. Verify the override, `kind_map`, unknown-intent and spam
  scenarios with table-driven tests, and the "same signal, same route, whichever classifier" scenario
- [x] 5.2 Pass `{difficulty, source, intent, domain}` on the hand-off and record `route_intent` and `route_domain` on
  the child run; difficulty-based tier selection is unchanged. Verify end to end with fakes
- [x] 5.3 Verify the full existing parity suite and the inline, connector and `emit_difficulty` router tests pass
  unchanged

## 6. Recording and the shadow

- [x] 6.1 Record `routing_signal` (signal, shadow, decision, catalog name, version, hash and prompt hash) in the
  ledger and the `harness.route.*` attributes on the routing span (D9). Verify the "signal is visible on the run"
  scenario and that ingest events are unchanged
- [x] 6.2 Implement the shadow classifier (D8): concurrent with step 1, recorded only, failures recorded without
  failing the turn, counted in budgets. Verify the "shadowing the local classifier" scenario and a failing shadow

## 7. Agreement and export

- [x] 7.1 Implement the agreement report (D10) and its route. Verify the spec scenario (81% domain agreement with a
  confusion table, intent not covered) with seeded runs
- [x] 7.2 Implement the JSONL export with the `source` filter and the exclusions. Verify the "export can train a new
  head" scenario, including the exclusion of guarded and withheld inputs and the `source=classifier` filter

## 8. Catalog API

- [x] 8.1 Add `/api/harness/catalog/{name}` (get, versions, validate, save with `accept_impact`). Verify each route
  with API tests, including 404, 409 (impact) and 422 (invalid)

## 9. Reference routers

- [x] 9.1 Update `harness/reference/default-router.yaml` to catalog rules (D13) and add `default-router-llm.yaml`.
  Verify both validate, and that they differ only in name, description, the classifier and shadow slots
- [x] 9.2 Seed the catalog with `make harness-seed`, leaving registered agents untouched. Verify seeding is
  idempotent on a scratch DB and that an existing connector-rules `default-router-agent` is unchanged
- [x] 9.3 Move the operator's existing `default-router-agent` onto catalog rules through a new, promoted revision,
  and verify a routed turn records a catalog signal (requires the classifier service to be running)

## 10. Frontend

- [x] 10.1 Add catalog types and hooks, routing-signal types, and agreement and export hooks. Verify with `tsc`
- [x] 10.2 Add the Catalog view on the Harness page (current version, history, edit with validation errors and
  the impact report, accept impact). Verify with vitest
- [x] 10.3 Show a run's routing signal (each dimension with its source and confidence, the decision and the catalog
  version) in the run detail. Verify with vitest
- [x] 10.4 Add the classifier agreement and export panel for catalog routers. Verify with vitest

## 11. Docs and verification

- [x] 11.1 Add a "Task catalog" section to `harness/README.md` (dimensions, signal maps, using a chat-model classifier,
  the shadow, the agreement and export loop for improving the local classifier, `kind_map`). Verify its YAML examples
  validate with a doc test
- [x] 11.2 Verify `git diff --stat main -- agents/` is empty and the existing agent tests pass
- [x] 11.3 Run the full backend suite, ruff, the frontend tests, `tsc`, eslint, and `openspec validate --strict` for
  all three open changes, and verify all pass

## 12. Producers and the difficulty estimation order (design.md D15)

- [x] 12.1 Add `difficulty.estimate` (classifier, llm, heuristic; default `[llm, heuristic]`) and
  `difficulty.llm_min_confidence` to the catalog model, omitted at defaults, plus difficulty-score signal maps and
  their validation. Update `harness/catalog/tasks.yaml` and the published schema. Verify that a catalog without
  them keeps its hash, and test the new validation rules
- [x] 12.2 Replace `source` with `producer` (method, model, step, head and label, tool) everywhere a signal is built.
  Ask for confidences in the generated tool schemas. Implement difficulty selection by the estimation order, with
  rejected candidates recorded. Verify the spec's four "Difficulty is estimated in the catalog's declared order"
  scenarios and the updated completion and chat-model scenarios
- [x] 12.3 Emit flat `harness.route.<dim>.method` and `.model` attributes and remove `harness.route.sources`; filter
  the export by method and model; name the methods in the agreement report. Verify the "traces can be filtered"
  scenario and the export filter
- [x] 12.4 Add migration 0023 converting existing `routing_signal` sources to producers (and back on downgrade).
  Verify with an upgrade/downgrade test over sample rows
- [x] 12.5 Show producers (method and model) in the run's routing signal view, and method/model export options in the
  agreement panel. Verify with vitest
- [x] 12.6 Save the shipped estimation order to the live catalog as a new version through the API. Verify that a live
  routed turn records producers, and a difficulty method chosen by the order
- [x] 12.7 Update the README's "Task catalog" section, then run the full backend and frontend suites, lint and
  `openspec validate --strict`, and verify all pass

