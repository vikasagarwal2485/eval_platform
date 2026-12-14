# Design

## Context

See proposal.md for why. What exists today:

- **Routing record.** A routed run records its merged signal in `HarnessRun.routing_signal`. Each dimension carries a
  producer and confidence, and a classifier value below `min_confidence` survives only as a `discarded` entry. The
  record also has the shadow's signal (as the shadow classifier alone produced it), the decision and the catalog
  version.
- **Agreement and export.** `app/harness/catalog/report.py` computes agreement between classifier and shadow, and
  exports routed inputs, using the recorded, policy-redacted turn input.
- **Evaluators.** A hosted agent's `eval_config.evaluators` names its evaluator models. Registration refuses an
  evaluator that is one of the agent's declared models (`repo._check_no_self_evaluator`). The evaluation worker
  calls evaluators only through the gateway, with the platform evaluator key (`app.control.evaluator.prepare`), and
  only on providers the org baseline allows for the turn's classification.
- **Background work.** It runs on asyncio tasks started in the app lifespan: `EvaluationWorker`, and tier sweeps
  spawned through `rt.spawn`. There is no general scheduler.
- **Custom-kind classifiers.** They are providers with a `base_url`, resolved per slot by `custom_kind_endpoint`.
  The llms classifier server exposes `/classify`, `/tasks` and `/taxonomy`, but no version for its bundles.
- **Labeller qualification.** llms `route_eval` writes a JSON report with `taxonomy_hash`, per-backend fields
  (`accuracy`, `macro_f1`, per-class results, difficulty exact and within-one) and gate results.
- **Catalog.** It is versioned and saved through `catalog.store.save`, with an impact check. It has no draft state.
- **Live evaluation.** It excludes evaluators whose model took part in a turn; `app/core/eligibility.py` normalises
  model identity.
- **Pattern to copy.** Tier learning is the precedent: measure, recommend, then a human applies the change.

## Goals / Non-Goals

**Goals:**
- Collect labels without slowing down or changing routing.
- One mechanism for every catalog router whose classifier slot is custom-kind and that has an evaluator.
- Every number in a report or gate is reproducible from stored rows.

**Non-Goals:**
- Training classifiers inside the platform. Training stays in llms.
- Scheduling llms builds, or automatic promotion.
- Changing the taxonomy automatically.
- Live canarying of a candidate.
- Auth or reviewer roles beyond the existing `X-Actor` audit identity.
- Changing the existing `shadow_classifier` feature. It stays as it is for routers that compare two classifiers; the
  loop does not use it.

## Decisions

### D1. The labeller is the router's evaluator, called after the turn
The routing call answers only for unresolved dimensions, so it never gives an opinion on the turns the classifier
decided confidently, and those are where hidden misroutes are. The labeller must classify every dimension of every
turn, never affect the route, and be independent of the classifier and its teacher.

The router's evaluator already meets the independence rules: registration refuses an evaluator that is one of the
agent's models, and its calls go through the gateway under the org baseline's classification rules. So the loop's
labeller is one of the router's configured evaluators, chosen when the loop is enabled. The improvement worker asks it
to classify each turn's recorded input after the turn has ended. The router's spec does not change, and turning the
labeller on or off is a loop setting, not a spec revision.

**Alternatives:**
- A chat-model `shadow_classifier` inside the turn (this change's first design). Rejected: it adds a model to the
  router, so that model can no longer evaluate the router, and it needs extra budgets and post-answer recording.
- The evaluator as the in-turn shadow. Rejected: the evaluator would become one of the router's models and be refused
  as its evaluator.
- Labels from the routing call only, with partial coverage. Rejected.

### D2. Record the classifier's own signal instead of reconstructing it
`classify_with` already holds the classifier's signal before completion. The routing record gains `classifier_signal`:
the classifier's own value, confidence and whether it cleared its threshold, per dimension (`signal.own_view`). It
includes values below `min_confidence`, which `from_custom` otherwise moves to `discarded`.
- **Why not reconstruct:** rebuilding it from the merged signal plus `discarded` is fragile, because domain fitting
  and difficulty selection rewrite entries.
- **Older runs:** runs from before this change have no `classifier_signal`, so they are not compared, and no
  reconstruction is attempted.

### D3. The worker labels each turn through the gateway
For each run after its watermark, the improvement worker (D4):
1. applies the skip rules that need no label (guarded, denied, withheld input, classification above the loop's limit,
   no `classifier_signal`);
2. checks that the org baseline allows the labeller's provider for the run's classification, else skips the run as
   `labeller_not_allowed`;
3. sends one request through the gateway on the labeller's evaluator group, with the platform evaluator key
   (`prepare`, as the evaluation worker does): the catalog's classifier instructions and the turn's recorded input,
   with the classify tool's parameters as a JSON-schema `response_format`. Ollama enforces that schema, so
   `confidence` holds numbers (the in-turn shadow did not, notes.md);
4. reads the answer as the classify tool's arguments (`signal.from_tool_args`). Intent and domain keep their
   confidences; a domain the intent does not declare is dropped. Difficulty is taken as its band without the
   catalog's `llm_min_confidence`, because the labeller never routes;
5. stores the label in `harness_run_label` (one row per run: the model, the label view, any off-catalog values, and
   the call's latency and tokens), then compares the run (the outcomes table in the spec).

**Failures.**
- An answer that is not valid JSON for the schema is retried once. After that the run is stored with an error and
  skipped as `label_failed`.
- A gateway that cannot be reached, a 5xx answer or an unavailable evaluator key stops that router's pass for the
  tick without moving the watermark, so no turn is lost to an outage.

**Watermark.** The worker reads only finished runs. A run still `running` holds the watermark, because a later run can
finish first. One still running an hour after it started (the backend stopped mid-turn) is skipped as
`never_finished`. The turn itself is unchanged: no extra model call, budget or latency.

**Alternatives:**
- Label inside the evaluation worker, alongside judging. Rejected: labels would depend on evaluation sampling and its
  quiet period, and a labelling failure would mix with judgement errors. Both workers share the gateway path instead.
- Put the classification into the judge prompt. Rejected: it would change the scores already being compared.

### D4. Collection runs in a background worker, not in the request
An `ImprovementWorker`, started in the app lifespan like `EvaluationWorker`, ticks every few minutes. For each enabled
router it:
1. reads the live routed runs after its watermark (`started_at`, `id`), at most 50 per tick, because each one is a
   labeller call;
2. labels each run (D3), runs the comparison and writes items;
3. produces any report that is due.

Comparison is idempotent: there is a unique key per (run, dimension), and a run that already has a label is not sent
to the labeller again. Disabling the loop stops the ticks for that router.

### D5. Data model (migrations `0028_classifier_improvement` and `0029_improvement_labeller`)

| Table | Holds |
|---|---|
| `harness_improvement_config` | per router: enabled, the labeller (one of its evaluators), schedule, audit rate, classification limit, watermark, last report time |
| `harness_run_label` | one per labelled run: the labeller model, its label view per dimension, off-catalog values, error, latency and tokens |
| `harness_labeller_report` | an uploaded `route_eval` JSON for a labeller model: the model, taxonomy hash, gate results, uploaded by and at |
| `harness_label_item` | one per (run, dimension): outcome, the classifier's value and confidence, the labeller's value and confidence, catalog version, status (`open`/`resolved`/`discarded`/`auto`), final value, destination (`train`/`gold`), reviewer |
| `harness_gold_turn` | a turn sent to fresh gold, with its resolved labels |
| `harness_classifier_report` | a health report: window, body, findings |
| `harness_classifier_release` | a candidate: provider, endpoint, version, training cut-off, frozen-gold report, evaluation, gates, status (`registered`/`evaluated`/`passed`/`failed`/`promoted`/`superseded`/`rolled_back`), recommended thresholds, the release it replaced |

- **Training rows** are `agreed_unsure` items, which are resolved automatically, plus resolved items with
  destination `train`.
- **Gold-only rule:** a turn in `harness_gold_turn` excludes all of its items from training. This is enforced in the
  export query and in the release evaluation's set selection.

### D6. Text is referenced, not copied
Items and gold turns reference the run and turn. The export joins the turn's recorded input, which is already
redacted. So the agent's `retention_days` and agent deletion remove training and gold text as well; privacy wins over
keeping data. Fresh gold can therefore shrink. The health report shows the gold count, and the release gates treat a
set under 30 rows per head as insufficient.

### D7. Translating catalog values back to classifier labels
- **Intent and domain:** use the inverse of the catalog's signal maps (`intent` map, the `label` head's `domain` map).
  A value with no inverse entry, or with several candidate labels, makes the row excluded and counted, never guessed.
- **Difficulty:** the classifier level whose anchor score falls in the band, through the `difficulty` map.

For the shipped catalog all three maps are the identity.

### D8. Audit sampling is deterministic
An `agreed_confident` dimension is audited when `sha256(run_id:dimension)`, read as a fraction, is below the audit
rate. This is reproducible and needs no stored random state. Changing the rate affects only turns compared after the
change.

### D9. Labeller qualification comes from an uploaded `route_eval` report
`POST .../improvement/labeller-reports` accepts the JSON. The platform:
1. picks the backend whose name matches the labeller's model, using the eligibility module's identity
   normalisation;
2. reads its four gate values;
3. compares the report's `taxonomy_hash` with the hash the classifier endpoint's `/taxonomy` returns.

Enabling the loop needs a report that passes for the chosen labeller and the current taxonomy. The platform does not
run `route_eval` itself: the gold set lives in llms. `route_eval` measures the model on the llms prompt, while the
platform asks with the catalog's prompt and schema. The health report's agreement figures and the review outcomes
show how the labeller does on the platform's prompt.

### D10. Classifier version (llms dependency)
The llms server's `/tasks` gains a `version` per head: the sha256 of that head's bundle files. The platform reads
`/tasks` once per endpoint (cached for 5 minutes) and records `classifier_version`, a combined hash of the routing
heads' versions. An endpoint without versions is recorded without one, as the spec requires.

### D11. Candidates run as a second classifier server, promoted by repointing the provider
A candidate is served by its own `classifier_model.server` process (for example `--port 8766 --artifacts
artifacts-candidate`) and registered as its own custom-kind provider.
- **Evaluation** calls `/classify` on the candidate's and the current provider's endpoints for the same rows, in
  batches.
- **Promotion** sets the router classifier provider's `base_url` (for example `classifier_model`) to the candidate's
  endpoint, then saves the catalog with the confirmed thresholds through `catalog.store.save`. Both happen in one DB
  transaction and are audited as `classifier.promote`.
- **Rollback** restores the previous release's `base_url` and thresholds the same way.

The provider and the catalog are shared, so the confirmation screen lists every router using that provider. Thresholds
apply only to custom-kind heads; chat-model classifiers on the same catalog are unaffected.

**Alternative:** restart the production server with new artifacts. Rejected: it is not atomic with the thresholds,
and rollback needs the old files back.

### D12. Recommended thresholds
For each head, the candidate's and the current classifier's confidence/accuracy tables are computed on fresh gold
plus the post-cut-off rows. The recommendation is the lowest threshold in {0.5, 0.55, …, 0.95} at which the
candidate's accuracy is at least the current classifier's accuracy at the catalog's current `min_confidence`. When no
threshold qualifies, the current value is kept and a note is added.

### D13. Choosing the labeller among the router's evaluators
The loop's `labeller` setting names one of the router's configured evaluators. When it is not given, the platform
takes the first configured evaluator that has a passing labeller report for the classifier's taxonomy. Enabling is
refused when the router has no evaluator, or the named labeller is not one of them. Registration already keeps an
evaluator out of the router's own models, so the labeller's independence needs no further check. Removing the
labeller from the router's evaluators makes the worker skip that router's runs as `labeller_not_configured` until the
loop is re-enabled with another labeller.

### D14. llms side (a separate change in the llms repository)
- `/tasks` versions (D10).
- `prepare_routing --platform-rows <file>`: training rows join the pool with `source` `platform:*`, and get casual
  copies and gold de-duplication like other rows. The platform's fresh gold is **not** imported into llms gold; it
  stays the platform's release set.
- The health report shows a suggested `--extra-batches` command for its findings' cells.

### D15. One job per model
The labeller must be independent of the classifier's teacher. The classifier is distilled from `qwen3:8b`'s labels,
so a `qwen3:8b` labeller would agree with the classifier's learned mistakes and those turns would never reach review.

| Role | Model | Why |
|---|---|---|
| Teacher and checker (llms `prepare_routing`) | `qwen3:8b`, thinking off | cheap bulk generation, about 2 s a call |
| Routing model (`router.yaml`) | `qwen3:8b`, thinking off | on the answer path for deferred turns; its answers are never labels |
| Evaluator and labeller | the router's evaluator, `gemma4:e4b` on the hosted router | independent of the teacher; called after the turn (D3) |
| Gold | people | never model-labelled; teacher drafts are only candidates |

The teacher does not move to `gemma4:e4b`. If it did, the labeller would have to move to `qwen3:8b` to stay
independent, at about four times the generation cost. `gemma4:e4b` is also not used as the `--checker`, which would
make the classifier learn its labeller's view. Over time `--platform-rows` replaces synthetic rows with labels that
the labeller agreed with or a person decided. A router whose evaluator is a cloud model gets cloud labels on the turns
its classification allows to go there; the labeller report must still pass for that model.

## Risks / Trade-offs

- **[Tiny volume]** About 40 live routed runs so far, so most findings will be "insufficient". → Findings carry counts
  and a minimum sample size. The release gates treat small sets as insufficient, not as passes. Targeted teacher
  batches (D14) carry the early improvement.
- **[Labeller bias]** gemma4's systematic errors become training labels through `agreed_unsure`. → The labeller must
  pass the gates on frozen gold, so its error rate is known. Every disagreement and an audit sample get a human. Fresh
  gold and frozen gold gate every release.
- **[Review load]** Disagreements could flood the queue. → The queue is ordered by classifier confidence, confident
  disagreements first, since they are the likeliest misroutes. Unresolved items never block the loop.
- **[Shared provider and catalog]** Promoting changes every router that uses the provider. → The confirmation lists
  them, and rollback is one step.
- **[Extra load]** One labeller call per routed turn, plus the evaluator's judging. → Both run in background workers,
  never on the answer path. The worker takes at most 50 runs per tick, and an outage only delays labels (D3).
- **[Labels lag]** Labels arrive on the worker's next tick, minutes after the turn. → Nothing waits for them; reports
  are weekly.
- **[Labeller differs from the evaluator's job]** A good judge is not necessarily a good labeller. → The labeller
  report gates every labeller, and its review outcomes show in the health report.
- **[Gold shrinks under retention]** → D6. The report shows the gold count, so an operator can extend retention.

## Migration Plan

1. llms: `/tasks` versions, then restart the classifier server. Run `route_eval` for the labeller model.
2. Platform: migrations `0028` and `0029`, the worker, APIs and UI. Nothing collects until a router is enabled.
3. Reference specs: `router.yaml` and `default-router.yaml` are unchanged by this change. A registered router that
   gained a shadow during this change's first design (`classifier-router-agent-hosted` revision 6) moves to a new
   revision without it.
4. Configure the labeller as the router's evaluator, upload its report, then enable the loop with that labeller.

**Rollback:** disable the loop. Collected rows stay; dropping them is a separate, explicit action.

## Open Questions

- Whether reviewers need a permission separate from other operators. It can be added later without changing the data
  model.
- The worker's tick interval (default 5 minutes). It is tunable by setting and changes no behaviour.
