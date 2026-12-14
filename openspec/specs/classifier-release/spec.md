# classifier-release Specification

## Purpose

Moves a retrained local classifier into production only after it is measured against the one it replaces, and
only with a person's approval. Its thresholds move with it, and the previous classifier can be restored in one step.

## Requirements

### Requirement: A candidate classifier is registered as a release
An operator SHALL be able to register a candidate classifier for a catalog router's classifier slot. A release
records:
- its endpoint, a registered custom-kind provider serving the candidate;
- the version the endpoint reports for its heads;
- the cut-off time of the training export it was built from;
- optionally, the classifier build's routing-evaluation report on the frozen gold set, and the current classifier's
  report as a baseline.

Registration SHALL be refused when:
- the candidate's provider is not a registered custom-kind provider, or is the production provider itself;
- the endpoint does not answer;
- a head the catalog reads is missing;
- a head can emit a label that the catalog's signal maps do not map and the current classifier's same head does not
  emit. The catalog keeps no list of deliberately unmapped labels (such as `none` and `spam`), so a label the current
  classifier already emits unmapped is accepted.

#### Scenario: A candidate with an unmapped label is refused
- **WHEN** a candidate's intent head can emit `billing`, which the catalog's intent signal map does not list
- **THEN** registration is refused, naming the head and the label

### Requirement: A release is evaluated against the current classifier on the same inputs
Evaluating a release SHALL classify the same inputs with both the candidate and the current classifier, and SHALL
report each head's accuracy, macro-F1 and confidence/accuracy table on each set:
- the router's fresh gold;
- the reviewed and agreed rows labelled after the release's training cut-off. Rows from before the cut-off may
  have been in its training data and SHALL NOT be used.

When the release has a frozen-gold report, it SHALL be shown next to the current classifier's.

From the evaluation, the release SHALL get recommended `min_confidence` values: per head, the lowest threshold whose
accuracy on fresh gold and post-cut-off rows meets the catalog's current accuracy at its current threshold.

#### Scenario: Pre-cut-off rows are excluded
- **WHEN** a release's training cut-off is 1 December and a reviewed row was labelled on 28 November
- **THEN** that row is not in the release's evaluation

### Requirement: A release passes gates before it can be promoted
A release SHALL be marked `passed` only when, on its evaluation:
- no head's accuracy on fresh gold is more than 0.01 below the current classifier's;
- when a frozen-gold report is attached, no head's macro-F1 is more than 0.02 below the current classifier's report.

Otherwise it SHALL be marked `failed`, with each missed gate. A set with fewer than 30 rows for a head SHALL be
reported as insufficient for that head and SHALL NOT pass or fail it. A release none of whose gates could be judged
SHALL be marked `insufficient`, and SHALL NOT be promotable.

The frozen-gold gate compares the release's report with the current classifier's: the report of the currently
promoted release, or the baseline given at registration. Without either, that gate is insufficient.

#### Scenario: Too little data is not a pass
- **WHEN** a release is evaluated on 5 fresh-gold rows and has no frozen-gold report
- **THEN** it is marked `insufficient` and cannot be promoted

#### Scenario: A regression fails the release
- **WHEN** the candidate's label accuracy on fresh gold is 0.86 and the current classifier's is 0.89
- **THEN** the release is `failed`, naming the label head and both values

### Requirement: Promotion is a person's decision and moves the model and its thresholds together
Only a `passed` release SHALL be promotable, and only by an explicit, audited action by a person. Promotion SHALL, in
one step:
- point the router's classifier provider at the release's endpoint;
- save a new catalog version whose signal `min_confidence` values are the release's recommendations, which the
  person may edit before confirming.

The catalog save goes through the catalog's own impact check. Thresholds cannot change which kinds are routable, so
an impact the current catalog already has is accepted, and any new impact refuses the promotion and leaves the
provider unchanged. The loop SHALL NOT promote anything automatically.

#### Scenario: Promotion swaps the endpoint and the thresholds
- **WHEN** a person promotes a passed release recommending intent 0.75
- **THEN** the classifier provider serves the release's endpoint, a new catalog version has the intent signal's
  `min_confidence` at 0.75, and both are in the audit log under the release

### Requirement: The previous release can be restored in one step
Promoting a release SHALL keep the one it replaced. Rolling back SHALL restore the previous release's endpoint and
save a catalog version with that release's thresholds, audited, without re-evaluation.

#### Scenario: Rollback restores endpoint and thresholds
- **WHEN** a person rolls back after a promotion
- **THEN** the classifier provider serves the previous endpoint, and the newest catalog version carries the previous
  release's `min_confidence` values
