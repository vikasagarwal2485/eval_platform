# Tasks

## 0. Prerequisites (llms repository, separate change)

- [x] 0.1 In llms, add a per-head `version` (sha256 of the bundle files) to the classifier server's `/tasks`
  response, and add `prepare_routing --platform-rows <file>`, whose rows join the pool as `platform:*` sources with
  casual copies and gold de-duplication (D10, D14). Verify with llms tests and a restarted server whose `/tasks` shows
  versions
- [x] 0.2 Run `route_eval` with `--backend "llm:http://localhost:11434#gemma4:e4b"` on the 340-row gold set, and
  record whether it meets the acceptance gates (intent macro-F1 0.85, label 0.80, difficulty exact 0.70, within-one
  0.95). If it misses any, stop and report before changing any router, because the labeller would not qualify
  - Result (2026-12-12, `llms/reports/routing/20261212T154802Z.json`): **passed**. Intent macro-F1 0.923, label 0.920,
    difficulty exact 80.9%, within one level 98.5% (qwen3:8b: 0.922 / 0.812 / 78.8% / 97.9%). 5 of 340 answers were
    invalid. Latency p50 10.0 s, p95 17.5 s, measured while the backend suite ran on the same machine (qwen3 with
    `effort=none`: 2.3 s).

## 1. Routing record

- [x] 1.1 Record `classifier_signal` (the classifier's own value and confidence per dimension, including
  below-threshold values) in the routing record (D2). Verify with a routing test where the classifier says `qa` at
  0.55 and the routing call decides `support`: the record keeps `qa` at 0.55
- [x] 1.2 Read `/tasks` versions per custom-kind endpoint (cached for 5 minutes). Record `classifier_version` on the
  routing record and the `classify` span, omitting it when the endpoint reports none. Verify both cases with a mocked
  classifier transport
- [x] 1.6 Found in the live check (notes.md): make a still-running run hold the comparison watermark, skipping it as
  `never_finished` only an hour after it started, and record `started_at` on chat-model classify and routing spans.
  Verify with a test where a later run finishes first, and with a chat classify span's duration covering its call
- [x] 1.4 Extend the export with the classifier's own and the shadow's (when a router has one) value and confidence per dimension, and split
  agreement into confident and deferred (spec `agent-harness-catalog-routing`). Verify with report tests, including
  the "deferred value is still exported" scenario

## 2. Data model and configuration

- [x] 2.1 Add migration `0028_classifier_improvement` with the six tables in D5, including the unique (run,
  dimension) key. Verify upgrade and downgrade on a scratch DB, and that `alembic check` reports no drift
- [x] 2.2 Add labeller-report upload (D9): parse the `route_eval` JSON, match the labeller's model by normalised
  identity, store the gate results and taxonomy hash. Verify with the real report from
  `llms/reports/routing/20261210T200314Z.json` (qwen3 passes), a doctored failing one, and a taxonomy-hash mismatch
- [x] 2.3 Add enable, disable and settings for a router's loop with every precondition in the spec, including the
  evaluator check through the eligibility module (D13). Verify each refusal scenario with API tests, and that
  disabling keeps rows

## 3. Comparison and review

- [x] 3.1 Implement the per-turn comparison:
  - the three outcomes;
  - the skip rules (guarded, denied, withheld, classification above the limit, no
    `classifier_signal`);
  - deterministic audit sampling (D8).

  Verify every scenario of "Every eligible routed turn is compared once", plus idempotence on re-run
- [x] 3.2 Add `ImprovementWorker` to the app lifespan. It ticks every 5 minutes (configurable), advances each enabled
  router's watermark and produces due reports. Verify with a worker test using injected time: two ticks process each
  run once, and a disabled router is skipped
- [x] 3.3 Add the review queue API: list (confident disagreements first), resolve (accept the classifier, accept the
  labeller, choose another catalog value, discard), destination training or gold, audited with `X-Actor`. Verify the
  review scenarios, including the gold-only rule
- [x] 3.4 Add the training and gold exports in llms columns, translating through the inverse signal maps (D7),
  excluding and counting rows that cannot be translated, recording the cut-off, catalog version and taxonomy hash.
  Verify that no text appears in both files and that counts by origin match

## 4. Health report

- [x] 4.1 Compute the report:
  - the decided share per head;
  - agreement split by confident and deferred, with confusion tables;
  - accuracy against reviewed labels by confidence band;
  - queue statistics;
  - the four finding types with minimum sample sizes and taxonomy cells;
  - a suggested `--extra-batches` command.

  Verify the "weak cell is named" scenario and each finding type with fixture data
- [x] 4.2 Store reports on schedule and on demand, and compute `recall_drop` against the previous report. Verify with
  two stored reports

## 5. Releases

- [x] 5.1 Register a release: the custom-kind provider endpoint, its reported version, training cut-off and an
  optional frozen-gold report. Refuse unreachable endpoints and heads emitting labels the signal maps do not cover.
  Verify both refusals with a mocked candidate
- [x] 5.2 Evaluate a release: classify fresh gold and post-cut-off rows with the candidate and the current
  classifier, and compute per-head accuracy, macro-F1, confidence tables and recommended thresholds (D12). Verify
  pre-cut-off exclusion and the threshold rule with fixture endpoints
- [x] 5.3 Apply the gates (fresh-gold accuracy within 0.01; frozen-gold macro-F1 within 0.02 when attached; under 30
  rows counts as insufficient). Verify `passed`, `failed` with the regression scenario, and insufficient
- [x] 5.4 Add promotion and rollback (D11):
  - repoint the provider and save the catalog thresholds in one transaction through `catalog.store.save`;
  - list the affected routers;
  - audit as `classifier.promote` / `classifier.rollback`;
  - refuse promotion of releases that have not passed.

  Verify the promotion and rollback scenarios, and that a failed catalog impact check leaves the provider unchanged

## 6. Frontend

- [x] 6.1 Add types and hooks for loop config, labeller reports, review items, reports and releases in
  `src/api/harness.ts`. Verify with `tsc`
- [x] 6.2 On the router's page, add the improvement section: enable with precondition errors, the review queue with
  resolve actions, the latest health report with findings, and the evaluator warning. Verify with vitest on mocked
  responses
- [x] 6.3 Add the releases view: register, evaluation comparison table, gates, and promote with the affected-routers
  confirmation and editable thresholds, plus rollback. Verify with vitest

## 7. Reference specs and docs

- [x] 7.2 Document the loop in `harness/README.md`: the evaluator as labeller and its qualification, the review flow, the
  exports and llms build flag, releases, promotion and rollback. Verify the docs tests pass

## 8. Verification

- [x] 8.1 Run the full backend and frontend suites, lint, the parity suite and `openspec validate
  add-classifier-improvement-loop --strict`, and verify all pass
- [x] 8.2 End to end, locally (observations and one open finding in notes.md):
  1. enable the loop on `classifier-router-agent-hosted` (revision 6, with the in-turn gemma4 shadow of the first design);
  2. send a confident-misroute request and a deferred request;
  3. confirm a review item and a training row appear;
  4. resolve the item and export;
  5. register the current bundle as a candidate and evaluate it (expect `insufficient` on a small gold set).

  Record the observations in this change's notes

## 9. The router's evaluator as the labeller (design revised after the live check)

- [x] 9.1 Revert the in-turn labeller: remove the pending-shadow recording (`ctx.pending_shadow`, the runtime's
  `_record_shadow` and `settle_shadows`) so a router's `shadow_classifier` runs as before this change, and restore
  `router.yaml` and `default-router.yaml` (no `labeller` slot or shadow, original budgets). Keep `classifier_signal`,
  `classifier_version` and the span `started_at` fix. Verify the existing shadow tests and the reference parity suite
- [x] 9.2 Add migration `0029_improvement_labeller`: `harness_improvement_config.labeller` and the
  `harness_run_label` table (D5). Verify upgrade and downgrade on a scratch DB and `alembic check`
- [x] 9.3 Label through the gateway (D3): one request on the labeller's evaluator group with the platform evaluator
  key, the catalog's classifier instructions and the turn's recorded input, the classify schema as `response_format`,
  one retry on an invalid answer, difficulty as a band without `llm_min_confidence`. Verify with a mocked gateway:
  a valid answer, an answer retried once, an answer still invalid (`label_failed`), and a domain the intent does not
  declare
- [x] 9.4 Collect with labels: skip rules before the call (including `labeller_not_allowed` from the org baseline and
  `labeller_not_configured`), store the label, compare, and stop the router's pass without moving the watermark when
  the gateway is unreachable. At most 50 runs per tick. Verify every scenario of "Every eligible routed turn is
  labelled and compared once", and that a labelled run is never sent again
- [x] 9.5 Choose the labeller on enable (D13): a named labeller must be one of the router's evaluators, otherwise the
  first evaluator with a passing report; remove the shadow and evaluator-exclusion conditions. Verify the enable
  scenarios, including "A labeller that is not one of the router's evaluators is refused"
- [x] 9.6 Read the labeller's cells and off-catalog values from `harness_run_label` in the health report, and show
  the labeller and its label per run in the UI. Verify the `low_agreement` and `uncovered` tests and vitest
- [x] 9.7 Update the harness README's loop section (labeller = evaluator, model roles) and this change's notes
- [x] 9.8 Live (2026-12-14: revision 7 promoted; the router's only evaluator is `@ollama-main/gemma4:e4b`, also the
  loop's labeller; three live turns labelled in 6-9 s each with numeric confidences, one `disagreed` band item and
  one `agreed_unsure` training row; the router turns made the same model calls as before): create and promote a revision of `classifier-router-agent-hosted` without the shadow and `labeller`
  slot, configure `gemma4:e4b` as its evaluator if it is not, re-enable the loop with it as labeller, send turns and
  confirm labels, items and that the answer's model calls are unchanged. Run the full suites, lint and
  `openspec validate --strict`
- [x] 9.9 The turn page shows a routed turn's routing decision as the labeller checked it, under the Evaluation
  heading next to the answer's score, or why it was not checked (loop off, pending, a skip rule, not labelled). An
  answer no evaluator may score names, for each evaluator, the turn model it is and the agent step that used it
  (`app/harness/improvement/turn_view.py`, `RoutingCheck.tsx`)
