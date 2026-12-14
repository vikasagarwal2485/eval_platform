# classifier-improvement-loop Specification

## Purpose

Turns a catalog router's live traffic into reviewed training and test data for its local classifier. The local
classifier is compared on every routed turn with an independent labeller, one of the router's evaluators;
disagreements go to a human, and a scheduled health report says where the classifier is weak.

## Requirements

### Requirement: The loop is enabled per router, only with a qualified labeller
An operator SHALL be able to enable the improvement loop for a hosted catalog router. The loop's labeller SHALL be one
of the router's configured evaluators: the one the operator names, or, when none is named, the first configured
evaluator with a passing report. Enabling SHALL be refused, naming each unmet condition, unless all of these hold:
- the router's classifier slot is a custom-kind classifier;
- the router has at least one evaluator configured, and a named labeller is one of them;
- a routing-evaluation report for the labeller's model has been recorded. The report must:
  - be for the routing taxonomy the router's classifier serves;
  - meet the routing evaluation's acceptance gates: intent macro-F1 at least 0.85, label macro-F1 at least 0.80,
    difficulty exact at least 0.70, difficulty within one level at least 0.95.

The loop's settings SHALL be:
- its labeller;
- its schedule (default weekly);
- its audit rate (default 0.02);
- the strictest data classification whose turns it may use (default `confidential`).

Disabling the loop SHALL stop collection and reports and SHALL keep the rows already collected. The router's spec and
its routing SHALL NOT change when the loop is enabled or disabled.

#### Scenario: A qualified labeller enables the loop
- **WHEN** a router with the local classifier and evaluator `gemma4:e4b` is enabled, and a recorded report for
  `gemma4:e4b` meets every gate for the classifier's taxonomy
- **THEN** the loop is enabled with `gemma4:e4b` as its labeller and the default schedule, audit rate and
  classification limit

#### Scenario: An unqualified labeller is refused
- **WHEN** the labeller's recorded report has intent macro-F1 0.79
- **THEN** enabling is refused, naming the intent gate and the measured value

#### Scenario: A labeller that is not one of the router's evaluators is refused
- **WHEN** the operator names `gemma4:e4b` as the labeller and the router's only evaluator is `qwen2.5:7b`
- **THEN** enabling is refused, saying that the labeller must be one of the router's evaluators

### Requirement: Every eligible routed turn is labelled and compared once, dimension by dimension
While the loop is enabled, each finished live routed turn of the router SHALL be labelled once by the labeller and
compared once, for intent, domain and difficulty band. Labelling SHALL happen after the turn, in the background:
the turn's answer, latency, model calls and budgets SHALL NOT depend on it.

The labeller SHALL be asked through the gateway with the platform's evaluator access, with the catalog's classifier
instructions and the turn's recorded input, for an answer that follows the catalog's classify schema. Its answer is
kept with the turn: its value and confidence per dimension, and any value outside the catalog. Its difficulty SHALL
be read as a band without the catalog's minimum confidence for model estimates, because the labeller never routes.

The comparison uses:
- the classifier's own value and confidence, including a value it produced below its `min_confidence`;
- the labeller's value and confidence.

A turn SHALL be skipped, without a labeller call, when:
- a guard short-circuited it;
- a policy denied it or withheld its input;
- its data classification is stricter than the loop's limit;
- the org baseline does not allow the labeller's provider for its data classification;
- it did not record the classifier's own signal.

A turn SHALL also be skipped when the labeller's answer is still not valid for the schema after one retry. When the
gateway cannot be reached or refuses the platform's evaluator access, no turn SHALL be skipped: collection SHALL stop
for that tick and resume from the same turn. A turn still running SHALL hold collection, so turns after it wait, and
one still running an hour after it started SHALL be skipped.

A dimension SHALL NOT be compared when either side has no value. Each compared dimension gets one outcome:

| Outcome | When | Result |
|---|---|---|
| `agreed_confident` | values equal and the classifier was at or above its `min_confidence` | nothing, except that a random share equal to the audit rate is queued for review as `audit` |
| `agreed_unsure` | values equal and the classifier was below its `min_confidence` | a training row labelled with that value |
| `disagreed` | values differ | a review item |

A turn SHALL never be compared twice, and the classifier's own value SHALL never become a label on its own.

#### Scenario: Agreement where the classifier was unsure
- **WHEN** the classifier says intent `support` at 0.62 (below 0.8) and the labeller also says `support`
- **THEN** a training row is recorded for the turn with intent `support` and origin `agreed`

#### Scenario: A confident disagreement goes to review
- **WHEN** the classifier says intent `chat` at 0.97 and the labeller says `support`
- **THEN** a review item is queued for the turn's intent, showing both values and confidences

#### Scenario: A gateway outage delays labels, it does not lose turns
- **WHEN** the gateway cannot be reached while the worker labels a turn
- **THEN** neither that turn nor any later turn is compared on this tick, and the turn is labelled and compared on a
  later tick

#### Scenario: A turn still running holds collection
- **WHEN** a turn is still running and a later turn has already finished
- **THEN** neither is compared on this tick, and both are compared once the first has finished

#### Scenario: A labeller the baseline does not allow is never sent the turn
- **WHEN** the labeller is a cloud model and the turn's classification is within the loop's limit, but the org
  baseline does not allow that model's provider for it
- **THEN** the turn is skipped as `labeller_not_allowed` and no request reaches the labeller

#### Scenario: A withheld input is not compared
- **WHEN** a policy withheld a routed turn's input
- **THEN** no comparison, training row or review item is recorded for it

### Requirement: Disagreements and audit samples are reviewed by a person
The router SHALL have a review queue of its `disagreed` and `audit` items. Each item shows:
- the turn's recorded (redacted) input;
- the dimension, and both values with their confidences;
- the catalog version.

A reviewer SHALL resolve an item by doing one of these:
- accepting the classifier's value;
- accepting the labeller's value;
- choosing another value the catalog declares for that dimension;
- discarding the item.

A resolved item SHALL go to exactly one destination, chosen by the reviewer: training data or the router's fresh
gold set. Gold takes all of a turn's resolved dimensions together, and a turn in fresh gold SHALL NOT also be in the
training data. Every resolution SHALL be audited with the reviewer.

#### Scenario: A reviewer corrects a disagreement into training data
- **WHEN** a reviewer resolves a `disagreed` intent item by choosing `support`, with destination training
- **THEN** a training row with intent `support` and origin `reviewed` is recorded, and the item is closed

#### Scenario: A turn goes to gold, not training
- **WHEN** a reviewer sends a turn to fresh gold, and the same turn also has an `agreed` training row
- **THEN** the turn is in fresh gold only, and its training row is excluded from every training export

### Requirement: The training and gold data can be exported for the classifier's build
The platform SHALL export a router's training rows and its fresh gold as two separate files. Each row has the
columns the classifier's dataset build reads: `text`, `intent`, `label`, `difficulty` and `source`.
- `label` is the catalog domain translated back to the classifier's label through the catalog's signal map.
- `source` is `platform:<origin>`, where origin is `agreed`, `reviewed` or `audit`.

Each export SHALL record:
- its cut-off time;
- the catalog version;
- the classifier's taxonomy identity.

Rows labelled under a catalog whose value for that dimension no longer exists SHALL be left out and counted.

#### Scenario: Gold never leaks into training
- **WHEN** both files are exported for a router
- **THEN** no input text appears in both, and the export lists each file's row counts by origin

### Requirement: A scheduled health report says where the classifier is weak
On its schedule, and on demand, the loop SHALL produce a health report for the router over its window. The report
SHALL contain:
- the share of turns the classifier decided without the routing call, per head;
- agreement with the labeller per dimension, with confusion tables, split between turns the classifier decided
  confidently and turns it deferred;
- accuracy against reviewed labels by confidence band;
- the review queue's size and resolutions.

The report SHALL also list findings. Each finding names its type and the taxonomy cells it concerns (intent, label,
level), so targeted training data can be generated for them. The finding types are:
- `low_agreement`: a cell whose agreement is below 0.8 over at least 20 comparisons;
- `recall_drop`: a value whose accuracy against reviewed labels fell by more than 0.05 since the previous report;
- `calibration_gap`: a confidence band whose accuracy is more than 0.1 below its lower bound;
- `uncovered`: inputs the labeller could not place in the catalog.

Reports SHALL be kept, so they can be compared over time.

#### Scenario: A weak cell is named
- **WHEN** over a week the classifier and the labeller agree on 12 of 30 turns the labeller placed in
  `support`/`product`
- **THEN** the report has a `low_agreement` finding for intent `support`, label `product`, with the counts
