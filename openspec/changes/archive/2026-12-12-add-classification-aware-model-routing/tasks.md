# Tasks

## 0. Prerequisites

- [ ] 0.1 Archive `add-config-first-agent-harness`, `add-tiered-model-routing` and `add-harness-task-catalog`, and
  verify `openspec validate add-classification-aware-model-routing --strict` still passes

## 1. Spec and validation

- [x] 1.1 Add `classify_as` and the `classify` action to `pii` and `pattern_guard` policies, and
  `governance.policy_fallbacks`, all omitted from the normalised form while unset. Regenerate the schema and verify
  every existing reference spec and the org baseline hash as before
- [x] 1.2 Implement the `policy_fallbacks` structural rules and the provider check with fallbacks (design.md D6).
  Verify the two validation scenarios and each structural rule's error path

## 2. Request classification

- [x] 2.1 Implement `app/harness/classification.py` (levels, `strictest`, `classify_request` over agent, caller,
  `classify_as` policies on the raw input, and parent), with `RequestClassification` (level, reasons, ignored).
  Verify the three classification scenarios with unit tests, including that a redacting policy still raises it
- [x] 2.2 Add migration 0024 (`harness_run.data_classification`, `classification_reasons`) with a full downgrade, and
  verify it with an upgrade/downgrade test

## 3. Enforcement

- [x] 3.1 Precompute per-key provider tags in the plan, including gateway fallbacks (D2). Implement
  `RunContext.resolve_slot` with the substitute, restrict_fallback and deny decisions, used by `chat` and
  `classify` (D3). Verify the "tightened baseline" and "allowed providers as before" scenarios, and that a disallowed
  gateway fallback is not sent
- [x] 3.2 Route the catalog router's classifier through `resolve_slot` (chat and custom-kind fallbacks both ways), and
  skip a disallowed shadow (D5). Verify the two Azure-router scenarios with fakes, and that no request reaches the
  Azure group for a confidential input
- [x] 3.3 Add the `allowed(tier)` predicate to tier selection, before the cost ceiling (D4). Verify the "skips a cloud
  high tier" scenario, and the combination with the cost ceiling
- [x] 3.4 Pass `data_classification` on hand-offs and accept it (enum) on the invoke API. Verify the child-inherits
  scenario and that a looser caller label is ignored and recorded

## 4. Live evaluation

- [x] 4.1 Gate evaluators by the turn's recorded classification in `EvaluationWorker._plan` (D7). Verify both
  live-evaluation scenarios, and that external agents' turns are unaffected

## 5. Recording and UI

- [x] 5.1 Record the classification and reasons in the ledger and on the root span, and the substitutions as
  decisions and span attributes (D8). Verify the "run explains why a local model answered" scenario
- [x] 5.2 Show the classification badge, its reasons and the substitutions in the run detail. Verify with vitest

## 6. References and the live system

- [x] 6.1 Update `default-router-llm.yaml` with `local_routing` and `policy_fallbacks`, and `harness/org-baseline.yaml`
  with the operator's `allowed_providers` and the `pii-confidential` policy (D9). Verify both validate, and that
  seeding is idempotent
- [x] 6.2 On the live platform: check the new baseline's compliance report, save it as a new version, then create and
  promote the `default-router-azure` revision. Verify a live `internal` request uses o3-mini and a live request
  containing an email address uses the local classifier and `gemma4:e4b`, with nothing sent to Azure

## 7. Docs and verification

- [x] 7.1 Document request classification, enforcement and policy fallbacks in `harness/README.md` (with a doc test
  for its YAML)
- [x] 7.2 Run the full backend and frontend suites, lint, the parity suite and `openspec validate --strict`, and verify
  all pass and `agents/` is unchanged

## 8. Inline policy fallbacks (operator request)

- [x] 8.1 Replace `governance.policy_fallbacks` with `policy_fallback` on a slot's model (implicit key
  `<slot>__policy`), allow a model-reference `shadow_classifier` (implicit key `driver__shadow`), and reject the
  deprecated form for new specs while honouring stored revisions. Verify validation, the gateway group and key scope,
  and the Azure-router scenarios with fakes
- [x] 8.2 Rewrite `default-router-llm.yaml` to the two-slot inline form and update the README and its doc test
- [x] 8.3 On the live platform, promote a `default-router-azure` revision in the inline form and repeat the 6.2 checks

## 9. Caller label in traces (operator request)

- [x] 9.1 Record the caller's declared label on every run, and put the reasons, the caller's label and whether it was
  ignored on the turn's root span. Show a matching caller label in the run detail. Verify all three caller cases
