# agent-harness-data-classification Specification

## Purpose

Decides every hosted request's data classification from local information before any model call, and enforces the
org baseline's allowed providers for that classification on every model and classifier call. Agents can then fall
back to local models automatically instead of sending a sensitive request to a provider the org does not allow.

## Requirements

### Requirement: Every hosted request is classified first, from local information only
Before any model or classifier call of a hosted turn, the runtime SHALL determine the request's data classification
as the strictest of:
- the agent's own `governance.data_classification`;
- a classification the caller declares on the invocation;
- the `classify_as` of every input policy (the org baseline's or the agent's) that matched the input.

Levels SHALL be ordered `public` < `internal` < `confidential` < `restricted`. A caller-declared classification looser
than the agent's own SHALL NOT lower it; it SHALL be ignored and recorded as ignored. Determining the classification
SHALL NOT call any model. A `pii` or `pattern_guard` policy MAY declare `classify_as`. A match SHALL raise the
classification whatever the policy's action, so a redacting policy still raises it.

#### Scenario: A PII match raises the request
- **WHEN** an `internal` agent with a `pii` input policy declaring `classify_as: confidential` receives a request
  containing an email address
- **THEN** the request is classified `confidential`, with the reason naming that policy, before any model is called

#### Scenario: A caller can only make a request stricter
- **WHEN** a caller invokes an `internal` agent declaring `restricted`, and separately declaring `public`
- **THEN** the first request is `restricted` (reason: caller); the second stays `internal`, and the caller's
  `public` is recorded as ignored

#### Scenario: No signal means the agent's own classification
- **WHEN** an `internal` agent receives a request with no declared classification that matches no `classify_as`
  policy
- **THEN** the request is `internal`, with the reason `agent`

### Requirement: Allowed providers are enforced on every call
Before every model call and every custom-kind classifier call, the runtime SHALL check the provider of the model it
would call against the org baseline in force, using that baseline's `allowed_providers` for the request's
classification. A call to a provider that is not allowed SHALL NOT be sent.

A change to the org baseline SHALL apply from the next call of every hosted agent, without any spec change.

#### Scenario: A tightened baseline stops a cloud call immediately
- **WHEN** the org baseline is changed so `internal` data may only go to local providers, and an `internal` agent
  whose model is an Azure OpenAI deployment (with no policy fallback) is invoked
- **THEN** no request is sent to Azure, and the turn ends `denied` with a policy decision naming the provider, the
  classification and the baseline version

#### Scenario: Allowed providers are called as before
- **WHEN** every provider an agent's models use is allowed for the request's classification
- **THEN** the turn's calls, outputs and recorded events are the same as before this change

### Requirement: A disallowed slot falls back to its declared policy fallback model
A slot's model object MAY declare `policy_fallback`, a model reference, for example
`routing: {model: '@azure-openai/o3-mini', policy_fallback: gemma4:e4b}`. A tiered slot MAY declare one too, used when
none of its tiers is allowed. The fallback SHALL be treated as a model of the agent: checked by every validation rule
that applies to a slot's model, given its own gateway group, and covered by the agent's scoped key. When a call's
provider is not allowed for the request's classification, the runtime SHALL call the fallback model instead, after
checking its provider the same way. When no allowed fallback exists, the call SHALL be refused and the turn SHALL end
`denied`. Every substitution and refusal SHALL be recorded as a policy decision, with:
- the original slot and model;
- the fallback model, if any;
- the provider and the classification.

A router's classifier slot MAY fall back to a custom-kind classifier, and the router SHALL then classify through it.
Route resolution SHALL be unchanged: the same catalog, rules and kind binding. A router's shadow classifier MAY be
given as a model reference instead of a slot name.

#### Scenario: A fallback gets its own gateway group and key scope
- **WHEN** an agent whose `default` slot declares `{model: qwen3:8b, policy_fallback: gemma4:e4b}` is registered
- **THEN** the gateway has a group for each of the two models, and the agent's scoped key covers both

#### Scenario: The deprecated slot-to-slot form
- **WHEN** a new spec declares `governance.policy_fallbacks`
- **THEN** validation fails at that path, pointing to `policy_fallback`; a revision stored with it keeps falling back
  as before

#### Scenario: The Azure router uses local models for a confidential request
- **WHEN** `default-router-azure` (classification and routing on o3-mini, whose `policy_fallback`s are the local
  classifier and `gemma4:e4b`) receives a request classified `confidential`, and the baseline does not allow Azure for
  `confidential`
- **THEN** the request is classified by the local classifier and completed by `gemma4:e4b`, nothing is sent to Azure,
  and the run records both substitutions

#### Scenario: The same router still uses Azure for internal requests
- **WHEN** the same router receives an `internal` request, and the baseline allows Azure for `internal`
- **THEN** it classifies with o3-mini as before

### Requirement: Tiers and shadows on disallowed providers are skipped
For a tiered slot, a tier on a provider that is not allowed for the request's classification SHALL NOT be used. The
runtime SHALL use the nearest allowed tier, lower tiers first, and record the reason `provider_not_allowed`. When no
tier is allowed, the slot's policy fallback applies as for any slot. A shadow classifier on a disallowed provider
SHALL be skipped and recorded, and SHALL NOT fail the turn.

#### Scenario: A confidential hard question skips a cloud high tier
- **WHEN** a tiered slot's `high` tier is an Azure model, a `confidential` request selects `high` by difficulty, and
  Azure is not allowed for `confidential`
- **THEN** the call uses the `medium` tier, recorded as selected `high`, used `medium`, reason `provider_not_allowed`

### Requirement: Hand-offs carry the classification
A hand-off SHALL pass the request's classification to the target. The target's request classification SHALL be the
strictest of its own determination and the classification it received.

#### Scenario: A child agent inherits the parent's classification
- **WHEN** a router hands a `confidential` request to an `internal` chatbot
- **THEN** the chatbot's run is classified `confidential` (reason: `parent`), and its calls are checked against
  `confidential`

### Requirement: Validation accepts a slot with an allowed policy fallback
Spec validation SHALL keep rejecting a model whose provider is not allowed for the agent's own classification, unless
that slot declares a policy fallback whose model is allowed for it. Validation SHALL reject a policy fallback for a
non-classifier slot that is a custom-kind model, and a fallback that is itself not allowed SHALL NOT cover its slot.
A fallback is a model reference, so it cannot be tiered or chained.

#### Scenario: A cloud slot with a local fallback is valid for a confidential agent
- **WHEN** a `confidential` agent's routing slot is Azure (not allowed for `confidential`), with a local model as its
  `policy_fallback`
- **THEN** the spec validates

#### Scenario: A forbidden tier is accepted when another tier is allowed
- **WHEN** a `confidential` agent's slot has local `low` and `medium` tiers and an Azure `high` tier, and Azure is not
  allowed for `confidential`
- **THEN** the spec validates, and the runtime never calls the `high` tier for a `confidential` request

#### Scenario: Without the fallback it is still rejected
- **WHEN** the same spec has no policy fallback
- **THEN** validation fails at that slot, naming the provider and the classification, as before

### Requirement: The classification and its consequences are recorded
Each hosted run SHALL record its request classification, every reason that contributed to it (`agent`, `caller`,
`policy:<id>`, `parent`), any ignored caller label, and every substitution, skip and refusal the classification
caused, and the caller's declared label whenever one was sent, whatever its effect. The run's trace SHALL carry on the
turn `harness.data_classification`, `harness.data_classification.reasons`, `harness.data_classification.caller` (when
the caller sent one) and `harness.data_classification.caller_ignored` (when it was ignored), and
`harness.model.substituted_from` on each substituted call. The run detail SHALL show the classification, its reasons and the substitutions.

#### Scenario: The trace shows the caller's label
- **WHEN** a caller invokes an `internal` agent declaring `internal`, and separately declaring `public`
- **THEN** both turns' traces carry `harness.data_classification.caller` with the label sent, and the second also
  carries `harness.data_classification.caller_ignored=true`

#### Scenario: The run explains why a local model answered
- **WHEN** an operator opens the confidential run from the Azure-router scenario
- **THEN** it shows classification `confidential` (reason `policy:pii`), and that classification and routing were
  substituted from o3-mini to the local models because Azure is not allowed for `confidential`

### Requirement: Local entity recognition is local information
Classifying a request from local information only SHALL allow name and address detection that runs inside the
platform's own process. It SHALL NOT allow a call to any model service, gateway, provider or other process over the
network. The detector SHALL be ready before the platform accepts requests, so no request waits for it to load.

#### Scenario: A name raises an internal agent's request
- **WHEN** an `internal` agent whose org baseline has a `pii` input policy with types including `person` and
  `classify_as: confidential` receives "I am Alberto and i got charged twice in last invoice ABC-202611"
- **THEN** the request is classified `confidential` with the reason naming that policy, before any model is called,
  and without any network call to classify it

#### Scenario: The same request on a confidential agent
- **WHEN** a `confidential` agent with the same baseline receives the same request
- **THEN** the request is `confidential` with two reasons: `agent` and the policy

### Requirement: A failed entity detection counts as personal data
When name or address detection fails on a request (an error or a timeout), a `pii` policy that lists `person` or
`address` SHALL treat the request as containing personal data of those types: it raises the classification, and in
`deny` mode it denies. The failure SHALL be recorded with the decision. A redacting policy that cannot detect SHALL
deny the text rather than pass it unredacted.

#### Scenario: The detector errors
- **WHEN** name detection raises an error while classifying a request for an `internal` agent with
  `pii-confidential` (types including `person`, `classify_as: confidential`)
- **THEN** the request is classified `confidential`, and the decision records that detection failed
