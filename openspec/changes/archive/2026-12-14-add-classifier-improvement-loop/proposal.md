# Proposal

## Why

The local classifier (the llms intent, label and difficulty heads) is trained once, offline, on teacher data and a
fixed gold set. Nothing feeds what happens on live router traffic back into it. Its mistakes surface only when someone
reads a trace, as the qa/support misroute did. The platform already records most of the evidence a feedback loop
needs: each dimension's producer and confidence, why the classifier deferred, a shadow classifier, an agreement report
and a dataset export. What is missing is an independent label on every turn, a way to turn disagreements into reviewed
data, and a safe path from a retrained classifier back into production.

## What Changes

- **An independent labeller on every routed turn: the router's evaluator.** When the loop is enabled, a background
  worker asks one of the router's configured evaluators (`gemma4:e4b` on the hosted router) to classify each finished
  turn's recorded input against the catalog. The platform already keeps an evaluator out of the router's own models,
  so its labels are independent of the classifier and of the teacher data (`qwen3:8b`). It classifies every turn,
  including ones the classifier settled confidently. It runs after the turn, so routing, the answer's latency and the
  router's budgets are unchanged, and the router's spec needs no labeller slot or shadow.
- **A quality bar for the labeller.** An evaluator can be the labeller only after the llms routing evaluation on the
  gold set shows it is good enough: intent macro-F1 at least 0.85, label 0.80, difficulty exact 0.70, within one level
  0.95 (`qwen3:8b` measured 0.92, 0.81, 79%). The measured scores are recorded.
- **Turning disagreement into reviewed data.** For each routed turn, the classifier's signal is compared with the
  labeller's, dimension by dimension:
  - **Agreement where the classifier was unsure:** a training row with `gemma4`'s label. These teach the classifier
    confidence.
  - **Disagreement, whether the classifier was confident or unsure:** queued for human review.
  - **Agreement where the classifier was confident:** nothing to do, except a small random audit sample, also queued,
    because two models can be wrong the same way.

  A human-reviewed row becomes either a fresh gold row or a training row, never both. Turns whose classification does
  not allow their text to be kept for training are excluded. No label ever comes from the classifier's own prediction.
- **A classifier health report**, produced on a schedule (weekly by default), per router:
  - the share of turns the classifier decided on its own, per head;
  - agreement with the labeller per dimension, with confusion tables;
  - calibration: accuracy against the labeller and reviewed labels, by confidence band;
  - the review queue's size and outcomes;
  - findings such as "support recall against reviewed labels dropped" or "inputs no intent fits". Each finding names
    the weak taxonomy cells, so the llms build can generate targeted teacher batches for them.
- **A training dataset export for llms:** the reviewed and agreed rows, plus fresh gold. Each row records its origin
  (`agreed`, `reviewed`, `audit`), the catalog version and the taxonomy hash. Gold and training rows are kept separate,
  and the export never mixes them.
- **Releasing a retrained classifier.** A candidate classifier bundle is registered as a release and evaluated before
  it can replace the current one:
  - on the frozen gold set, with no head allowed to regress beyond a tolerance;
  - on fresh gold, where it must not be worse than the current bundle;
  - on recently labelled traffic, replayed offline. The candidate is never served live before promotion.

  The release also records the candidate's confidence/accuracy table. A human approves each promotion. Approval
  points the classifier provider at the candidate and saves a catalog version whose `min_confidence` values come from
  that table, in one audited step, because the thresholds only make sense with the model they were measured on. The
  person can edit the values before confirming. The previous bundle stays available for rollback. Nothing is promoted automatically, and the
  taxonomy never changes automatically: a finding of a possible new intent is a proposal for a person.
- **Evaluation of router turns is unaffected.** The labeller takes no part in the turn, so it can still judge it.

## Capabilities

### New Capabilities
- `classifier-improvement-loop`: the per-turn comparison of the classifier with the independent labeller, the
  review queue (disagreements and an audit sample), fresh gold, the scheduled health report with its findings, and
  the training-dataset export.
- `classifier-release`: candidate classifier bundles, their offline evaluation against frozen gold, fresh gold and
  recently labelled traffic, human-approved promotion that moves the model and its recalculated thresholds together,
  and rollback.

### Modified Capabilities
- `agent-harness-catalog-routing`:
  - the routed-input export gains, per dimension, the classifier's own value and confidence next to the shadow's;
  - agreement reporting distinguishes turns the classifier decided confidently from those it deferred;
  - each routed run records the classifier bundle's version.

The reference router specs are not changed: the labeller is configured on the router's evaluation settings, not in
its spec.

## Impact

- **Backend:** `app/harness/catalog/` (comparison, report, export), new review-queue, label, release and schedule
  models with migrations and API routes, and the release's catalog draft. The labelling call reuses the evaluation
  worker's gateway path (the platform evaluator key and evaluator groups).
- **Frontend:** the router's Tiering/Catalog area gains a review queue, the health report and a releases view.
- **Reference specs:** unchanged. `classifier-router-agent-hosted` revision 6, which gained a gemma4 shadow under this
  change's first design, is replaced by a revision without it.
- **Classifier serving:** releases need a classifier bundle version the platform can read, and a way to evaluate a
  candidate bundle without serving it live, for example a second `classifier_model.server` on another port. Design
  settles which.
- **llms (separate change in that repository):** the dataset build accepts the platform export as a source, and keeps
  its gold apart. Health-report findings drive `--extra-batches` for the named cells. `route_eval` is run for the
  labeller model. The candidate evaluation reuses `route_eval`.
- **Runtime cost:** one labeller call per routed turn, in a background worker, never on the answer path
  (`gemma4:e4b` takes about 9 s a call).
- **Data handling:** training, review and labelling use the recorded, redacted input. The labeller is called only
  through the gateway and only for turns whose classification the org baseline allows on its provider, as for
  judging. With a local evaluator, no turn text leaves the platform.
