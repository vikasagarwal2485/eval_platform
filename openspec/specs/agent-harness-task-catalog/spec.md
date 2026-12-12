# agent-harness-task-catalog Specification

## Purpose

Defines, once for the whole platform, what a request to a hosted router can be - its guards, intents, domains and
difficulty bands - independent of which classifier produces the signals, so every catalog router routes by the same
versioned, audited rules.

## Requirements

### Requirement: A task catalog defines guards, intents, domains and difficulty bands
The system SHALL accept a `TaskCatalog` document with:
- **guards**, each with an id, a signal and an action of `short_circuit` with a response;
- **intents**, each with an id, a description, examples, a target agent kind and an optional list of domain labels;
- **difficulty bands**: named, contiguous ranges covering [0, 1];
- a **difficulty estimation order**, drawn from `classifier`, `llm` and `heuristic` (default `[llm, heuristic]`), and
  an optional **minimum confidence for LLM difficulty estimates**;
- **signal maps**, which translate a custom-kind classifier's heads and labels into guards, intents, domains or
  difficulty scores, each with an optional minimum confidence;
- **overrides**, each naming an intent and a difficulty band and replacing that intent's target agent kind;
- a **default** for an unknown intent, which SHALL be `error`.

Validation SHALL reject, each issue with its path:
- duplicate ids;
- bands that overlap, leave gaps or do not cover [0, 1];
- a signal map or override that names an undeclared intent, domain, guard or band;
- a difficulty signal map score outside [0, 1];
- an estimation order with an unknown or repeated method;
- an intent without a target kind;
- any unknown field.

#### Scenario: The shipped catalog validates
- **WHEN** `harness/catalog/tasks.yaml` is validated
- **THEN** it is valid and declares:
  - the guard `spam`;
  - the intents `chat`, `qa`, `reasoning`, `generation` and `classification`;
  - the bands `simple`, `moderate` and `complex`;
  - the difficulty estimation order `[classifier, llm, heuristic]`, with a minimum LLM confidence of 0.6.

#### Scenario: A catalog saved before the estimation order existed is unchanged
- **WHEN** a stored catalog version declares no estimation order
- **THEN** it behaves as `[llm, heuristic]` with no minimum confidence, and its content hash is unchanged

#### Scenario: A gap between bands is rejected
- **WHEN** a catalog declares the bands `simple` [0, 0.3] and `complex` [0.5, 1]
- **THEN** validation fails at `difficulty.bands`, naming the uncovered range

#### Scenario: A signal map naming an undeclared domain is rejected
- **WHEN** a signal map translates `ag_news` `Sports` into domain `football`, which the `qa` intent does not declare
- **THEN** validation fails at that map entry's path

### Requirement: The catalog is a versioned, audited platform resource
The system SHALL store the catalog as append-only versions, each with its content hash. It SHALL seed version 1 from
`harness/catalog/tasks.yaml` when none exists.

Saving a changed catalog SHALL create the next version and record an audit event with the actor; saving an unchanged
catalog SHALL create nothing. A new version SHALL apply to the next routed turn of every catalog router.

Before saving, the system SHALL report an impact on every hosted router using catalog rules:
- any target agent kind the catalog routes to that the router has no hand-off target for;
- any intent that has become unreachable.

The save SHALL be refused while any such router would be left with an intent it cannot hand off, unless the caller
explicitly accepts the impact.

#### Scenario: Editing the catalog creates a version
- **WHEN** an operator adds the domain `geometry` to the `reasoning` intent and saves
- **THEN** version 2 is stored and audited, and the next routed turn records catalog version 2

#### Scenario: A change that strands a router is reported
- **WHEN** a new catalog routes the `generation` intent to kind `generation`, and a catalog router has no hand-off
  target of that kind
- **THEN** the save is refused with an impact report naming the router and the missing kind, unless the impact is
  accepted
