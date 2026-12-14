# agent-harness-catalog-routing Specification

## Purpose

Routes a hosted router's requests by the shared task catalog. Its classifier may be a local custom-kind model or a
chat model, and both produce the same normalised signals, so route resolution is identical whichever classifier a
router uses. Each run records what each signal was and where it came from, which lets a local classifier be measured
against a better one and improved over time.

## Requirements

### Requirement: A router can route by the task catalog
A router spec SHALL accept catalog rules (`driver.rules: {catalog: <name>}`) in place of inline or connector rules.
Validation SHALL reject catalog rules that name an unknown catalog. It SHALL also reject them when the router cannot
hand off to every target kind the catalog can route to. The catalog decides which kind of agent a request needs;
the router binds kinds to its own agents. Each kind the catalog can route to (including through overrides) SHALL
either have exactly one hosted hand-off target of that kind, or be mapped in the router's `kind_map`. A `kind_map`
entry maps a catalog kind to another kind the router has a target for (for example `qa: chatbot`), or to `error`.
Routers using inline or connector rules SHALL behave exactly as before.

#### Scenario: The script router's hosted twin is unchanged
- **WHEN** `classifier-router-agent-hosted` (connector rules) runs any parity case
- **THEN** its recorded events, spans and outputs are identical to those before this change

#### Scenario: A missing hand-off kind is caught at validation
- **WHEN** a catalog router hands off only to `chatbot` and `reasoning` targets, and the catalog routes `qa`
  to kind `qa`
- **THEN** validation fails at `driver.handoff_targets`, naming kind `qa`, unless `driver.kind_map` maps `qa` to
  `chatbot`, `reasoning` or `error`

### Requirement: Classifiers of either kind produce the same normalised signal
Before resolving a route, a catalog router SHALL produce a normalised signal holding:
- the result of each guard;
- the intent;
- the domain, if any;
- the difficulty;

each with its confidence and its **producer**. The producer SHALL say how the value was obtained:
- `method`, one of:
  - `classifier_head`: a trained head's label, translated through a signal map;
  - `llm_classification`: a chat-model classifier's answer, constrained to catalog values;
  - `llm_estimate`: a value a chat model was asked to estimate because nothing measured it;
  - `heuristic`: the platform's deterministic rules;
  - `default`: no method produced a value;
- the `model` reference, when a model produced it;
- the `step`: `classify`, `complete` or `fallback`;
- for a classifier head, the head and its raw label.

The producer SHALL NOT name the router's role (for example "routing"), only what produced the value.

When the classifier slot is a **custom-kind model**, the router SHALL call it and translate its results through the
catalog's signal maps (method `classifier_head`). A result whose confidence is below its map entry's minimum SHALL
be discarded.

When the classifier slot is a **chat model**, the router SHALL make one forced, structured call whose instructions
and schema are generated from the catalog (intents with descriptions and examples, domains, guards and the
difficulty scale). It SHALL accept only values the catalog declares. Its intent, domain and guards are
`llm_classification`; its difficulty is an `llm_estimate`.

Any intent or domain still missing SHALL be completed by one further chat-model call (step `complete`, method
`llm_estimate`), made on the router's routing model slot, whose tool schema is generated from the catalog and limited
to the missing dimensions. While the intent is still unknown, that call SHALL also be asked for a domain. A
classifier's domain SHALL be kept only when it belongs to the final intent. Difficulty SHALL be produced as the
catalog's difficulty estimation order declares (see the next requirement). The chat-model calls SHALL go through the
gateway with the router's scoped key, budgets and policies, like any model call.

#### Scenario: The local classifier with routing-call completion
- **WHEN** the local classifier returns `ag_news` `Sports` at 0.9 and `spam` `ham`, and the routing call returns
  intent `qa` and difficulty 0.2
- **THEN** the signal is:
  - guard `spam` not triggered (method `classifier_head`, head `spam`);
  - intent `qa` (method `llm_estimate`, model `qwen3:8b`, step `complete`);
  - domain `sports` (method `classifier_head`, model `@classifier_model/classifier_model`, head `ag_news`, label
    `Sports`);
  - difficulty 0.2 (method `llm_estimate`), provided the completion call stated a confidence at or above the
    catalog's minimum for LLM difficulty estimates.

#### Scenario: A chat-model classifier provides every dimension in one call
- **WHEN** a router's classifier slot is an Azure OpenAI chat model that returns intent `reasoning`, domain
  `algebra` and difficulty 0.85
- **THEN** no completion call is made; the intent and domain record method `llm_classification` with the Azure
  model, and the difficulty records method `llm_estimate` with step `classify`

#### Scenario: A low-confidence classifier result is completed instead
- **WHEN** the local classifier returns `ag_news` `Business` at 0.4 against a map minimum of 0.6
- **THEN** that domain is discarded, and the routing call is asked for the domain

#### Scenario: Same signal, same route, whichever classifier
- **WHEN** two catalog routers, one with the local classifier and one with a chat-model classifier, produce the
  same normalised signal for a request
- **THEN** both resolve the same guard outcome, target kind and hand-off difficulty

### Requirement: Difficulty is estimated in the catalog's declared order
The catalog SHALL declare an ordered list of difficulty estimation methods drawn from:
- `classifier`: a classifier head mapped to difficulty by a signal map;
- `llm`: a chat model's estimate, from the chat-model classifier or the completion call;
- `heuristic`.

It MAY also declare a minimum confidence for LLM estimates. The router SHALL use the first method in that order that
yields an acceptable value:
- A classifier head's value is acceptable when it meets its signal map's minimum confidence.
- An LLM estimate is acceptable only when the model stated a confidence at or above the catalog's minimum (any
  stated or unstated confidence when no minimum is declared).
- A heuristic value is always acceptable.

The completion call SHALL be asked for difficulty only when `llm` is in the order and no method ranked before it
already yielded an acceptable value. Every candidate that was rejected SHALL be recorded with its reason. When no
method yields a value, the difficulty SHALL be absent (method `default`): the route then has no band and the target
agent uses its default tier.

#### Scenario: An LLM estimate without a confidence falls through to the heuristic
- **WHEN** the order is `[classifier, llm, heuristic]` with an LLM minimum confidence of 0.6, the local classifier has
  no difficulty head, and the completion call returns difficulty 0.0 with no confidence
- **THEN** the LLM estimate is recorded as rejected (`no_confidence`), and the difficulty comes from the heuristic
  with method `heuristic`

#### Scenario: A confident LLM estimate is used
- **WHEN** the same call returns difficulty 0.7 with confidence 0.8
- **THEN** the difficulty is 0.7 with method `llm_estimate`, model `qwen3:8b` and its confidence

#### Scenario: A classifier difficulty head comes first
- **WHEN** a signal map translates a `difficulty` head's label `hard` to 0.85 at confidence 0.9
- **THEN** the difficulty is 0.85 with method `classifier_head`, and the completion call is not asked for difficulty

#### Scenario: LLM estimates can be switched off
- **WHEN** the order is `[classifier, heuristic]`
- **THEN** no chat model is asked for difficulty, and any difficulty a chat-model classifier returns is recorded as
  rejected (`not_in_order`)

### Requirement: Routes are resolved from the catalog in a fixed order
Resolution SHALL proceed in this order:
1. Guards, in catalog order: the first triggered guard short-circuits with its response.
2. The intent's target kind, replaced by the first matching override for (intent, difficulty band).
3. That kind translated by the router's `kind_map`, if it has an entry.
4. The catalog default (`error`) when the intent is unknown or the resulting kind is `error`.

The router SHALL then hand off to its target of that kind and pass the difficulty, intent and domain. Difficulty
SHALL NOT pick the agent except through a declared override.

#### Scenario: An override sends a hard question to reasoning
- **WHEN** the signal has intent `qa` and difficulty 0.9 (band `complex`), and the catalog overrides `qa` +
  `complex` to `reasoning`
- **THEN** the request is handed to the router's `reasoning` target with difficulty 0.9

#### Scenario: A router binds a catalog kind to one of its agents
- **WHEN** the signal has intent `qa` and difficulty 0.2, the catalog routes `qa` to kind `qa`, and the router's
  `kind_map` maps `qa` to `chatbot`
- **THEN** the request is handed to the router's `chatbot` target, and the decision records catalog kind `qa` and
  routed kind `chatbot`

#### Scenario: Spam is guarded before routing
- **WHEN** guard `spam` is triggered
- **THEN** the turn ends with the guard's response, and no hand-off or routing resolution happens

### Requirement: Every routed turn records its signal
Each catalog-routed run SHALL record, on its routing span and in the run ledger:
- every dimension's value, confidence and producer, and every rejected candidate with its reason;
- the classifier model;
- the catalog version and hash;
- the resolved decision.

On the route span, each dimension SHALL be recorded as separate, filterable attributes (for example
`harness.route.difficulty.method` and `harness.route.difficulty.model`), not as one serialised value.

The routing classifier's `classify` span SHALL carry `harness.classify.outcome` - `decided` (nothing left for the
routing call), `needs_routing` or `guarded` - and `harness.classify.unresolved`: one `dimension:reason` entry for
exactly each dimension the routing call is asked for (`below_min_confidence`, `unmapped`, `not_in_catalog`,
`no_confidence`, `intent_unresolved` or `no_signal`), empty unless the outcome is `needs_routing`. A shadow
classifier's span SHALL NOT carry them.

#### Scenario: The signal is visible on the run
- **WHEN** an operator opens a catalog-routed run
- **THEN** it shows the intent, domain, difficulty and guard results, each with its method and model, and catalog
  version 1

#### Scenario: Traces can be filtered by how difficulty was produced
- **WHEN** a routed turn's difficulty came from the heuristic
- **THEN** its route span carries `harness.route.difficulty.method=heuristic` and no `harness.route.sources`
  attribute

#### Scenario: The classify span says why the routing model was called
- **WHEN** the local classifier settles the intent but its difficulty head answers `simple` at 0.83 under a
  `min_confidence` of 0.9
- **THEN** its classify span carries `harness.classify.outcome=needs_routing` and
  `harness.classify.unresolved=["difficulty:below_min_confidence"]`, and the routing call is asked for difficulty only

### Requirement: A shadow classifier is measured, never used
A catalog router MAY declare a `shadow_classifier` slot, of either kind. On each routed turn the router SHALL also
produce the shadow's signal for the same input and record it. The shadow SHALL NEVER affect the route. A shadow
failure SHALL be recorded and SHALL NOT fail the turn. The shadow's call SHALL count toward the router's budgets.

#### Scenario: Shadowing the local classifier
- **WHEN** a router with an Azure OpenAI classifier shadows the local classifier, and the two disagree on domain
- **THEN** the route follows the Azure classifier, and both signals are recorded for that run

### Requirement: Classifier agreement can be reported and a labelled dataset exported
For a catalog router, the system SHALL report how often the shadow agreed with the classifier, per dimension, over
a time window. Each dimension SHALL show agreement, counts and a confusion table by label. A dimension the shadow did
not produce SHALL be reported as not covered.

The system SHALL export, as JSONL, the router's routed inputs. Each line SHALL carry the label the router used for
each dimension, with that label's producer (method and model) and confidence, and the catalog version. The export
SHALL support keeping only labels from a given method and, optionally, a given model (for example only
`llm_classification` labels from `@azure-openai/gpt-4o-mini`) so the dataset can be restricted to the stronger
labeller. Inputs whose guard was triggered and inputs withheld by a policy
SHALL be excluded. Only inputs from live traffic SHALL be included.

#### Scenario: Agreement shows where the local classifier is weak
- **WHEN** over 200 routed turns the local shadow agreed with the Azure classifier on domain 81% of the time and
  never produced an intent
- **THEN** the report shows domain agreement 81% with its confusion table, and intent as not covered

#### Scenario: The export can train a new head
- **WHEN** an operator exports the router's dataset
- **THEN** each line has the input text and its `intent`, `domain` and difficulty band, each with its method, model
  and confidence, and no short-circuited or withheld input appears

### Requirement: Each routed run records the classifier's version
When a custom-kind classifier reports a version for its heads, every routed run SHALL record it with the classifier
model, on the run and on the `classify` span. A classifier that reports none SHALL be recorded without a version,
never with a guessed one.

#### Scenario: The version is on the run
- **WHEN** a router's local classifier reports version `sha256:ab12...`
- **THEN** the run's routing record and its `classify` span carry that version

### Requirement: The export and agreement report keep the classifier's own opinion
The routed-input export SHALL carry, per dimension:
- the value the router used, with its producer and confidence (as today);
- the classifier's own value and confidence, including a value below its `min_confidence`;
- the shadow's value and confidence, when a shadow ran.

The agreement report SHALL split each dimension's agreement between turns the classifier decided at or above its
`min_confidence` and turns it deferred.

#### Scenario: A deferred value is still exported
- **WHEN** the classifier said intent `qa` at 0.55 and the routing call decided `support`
- **THEN** the export line has the used intent `support`, the classifier's `qa` at 0.55 and the shadow's value
