# agent-harness-spec Specification

## Purpose

Defines the declarative agent spec: the single, versionable document from which the platform's harness builds,
validates and runs a hosted agent, so an agent's behaviour, model use, tools, policies and ownership are
reviewable as configuration rather than buried in code.

## Requirements

### Requirement: An agent is defined by one declarative spec document
The system SHALL accept an agent spec as a YAML or JSON document identified by `apiVersion: harness/v1` and
`kind: AgentSpec`, containing at minimum: a `name`, a `profile`, a `models` map of task-scoped model slots, and a
`driver`. It MAY additionally contain `description`, `instructions` (a system prompt and an ordered list of
skill names), `connectors`, `policies`, `budgets`, `output`, and `governance` (owner, data classification and
evaluation gate). The system SHALL treat YAML and JSON forms of the same content as the same spec.

#### Scenario: A minimal spec is accepted
- **WHEN** a spec with `apiVersion`, `kind`, `name`, `profile: chatbot`, one model slot and a `single_shot`
  driver is submitted
- **THEN** it is accepted, and omitted optional sections take their documented defaults

#### Scenario: An unknown apiVersion is rejected
- **WHEN** a spec declares an `apiVersion` other than `harness/v1`
- **THEN** it is rejected with an error naming the supported version

#### Scenario: Unknown fields are rejected, not ignored
- **WHEN** a spec contains a field the schema does not define (for example a misspelled `polices`)
- **THEN** it is rejected with an error naming the field's path, so a typo can never silently disable a policy

#### Scenario: YAML and JSON are equivalent
- **WHEN** the same spec is submitted once as YAML and once as JSON
- **THEN** both validate identically and produce the same content hash

### Requirement: A spec declares one of a fixed set of profiles
A spec's `profile` SHALL be one of `chatbot`, `reasoning`, `router`, `classification`, `qa` or `generation`.
The profile SHALL equal the hosted agent's registered kind and SHALL determine which drivers are permitted
(`chatbot`, `classification` and `generation`: `single_shot`; `reasoning` and `qa`: `pipeline`; `router`:
`router`) and which defaults apply. A `classification` profile SHALL declare an output label set, and a `qa`
profile SHALL include at least one `tool` step that uses a declared connector.

#### Scenario: Profile and driver must agree
- **WHEN** a spec declares `profile: chatbot` with a `pipeline` driver
- **THEN** it is rejected with an error naming the drivers permitted for that profile

#### Scenario: A classification spec must declare its labels
- **WHEN** a spec declares `profile: classification` without an output label set
- **THEN** it is rejected with an error explaining that a classification agent needs its label set

#### Scenario: A Q&A spec must retrieve through a connector
- **WHEN** a spec declares `profile: qa` with a pipeline that has no `tool` step
- **THEN** it is rejected with an error explaining that a Q&A agent must retrieve through a declared connector

### Requirement: Model slots use the registry's declared-model shape
Each entry in a spec's `models` map SHALL be keyed by a task type and SHALL accept exactly the shapes the agent
registry accepts for a declared model: a plain model reference, or an object with a model reference, optional
generation-parameter overrides and an optional fallback reference. Every model reference SHALL be validated the
same way registration validates it. Every slot a driver or step names SHALL exist in `models`, and every slot in
`models` SHALL be used by the driver.

#### Scenario: A step naming an undeclared slot is rejected
- **WHEN** a pipeline step names model slot `generation` but `models` has no `generation` entry
- **THEN** the spec is rejected with an error naming the step and the missing slot

#### Scenario: An unused slot is rejected
- **WHEN** `models` declares a slot that no driver setting or step uses
- **THEN** the spec is rejected, so no gateway group is created for a model the agent never calls

#### Scenario: A fallback reference is validated like its primary
- **WHEN** a slot declares a fallback reference that is not a valid model reference
- **THEN** the spec is rejected with an error naming the slot's fallback

### Requirement: Driver configuration is declarative
A `single_shot` driver SHALL declare its model slot and MAY enable conversation history with a maximum number of
prior turns. A `pipeline` driver SHALL declare an ordered list of uniquely identified steps, each either an `llm`
step (model slot, prompt template, whether the system prompt applies, whether thinking is recorded, and a span
kind label) or a `tool` step (connector, tool name and an argument template), plus which step's output is the
turn's final output and an optional workflow name. A `router` driver SHALL declare its classifier slot, its
routing model slot, its routing instructions, the maximum number of routing attempts, how routing rules are
resolved (inline rules or a connector tool), the hand-off kinds it may use, and an optional workflow name. Prompt
templates SHALL only reference the turn input and the outputs of earlier steps.

#### Scenario: A template referencing a later step is rejected
- **WHEN** a pipeline step's prompt template references the output of a step that runs after it
- **THEN** the spec is rejected with an error naming both steps

#### Scenario: A template referencing an unknown variable is rejected
- **WHEN** a prompt template references a variable that is neither the input nor an earlier step's output
- **THEN** the spec is rejected with an error naming the variable

#### Scenario: Inline routing rules use first-match semantics
- **WHEN** a router driver declares inline rules
- **THEN** each rule names a classifier task, a label (or `*`), an optional minimum confidence and an action
  (`short_circuit` with a response, or `handoff` with a target kind), and an unmatched result resolves to an error
  action. This is the same semantics as the existing routing-mapping tool.

### Requirement: Specs are validated against platform state before they can be stored
Beyond schema validation, the system SHALL reject a spec when: a skill it names does not exist; a connector or
tool it names is not registered, is disabled, or is not allowed by the org baseline policy; a model reference
resolves to a provider the org baseline disallows for the spec's data classification; a router's hand-off kinds
cannot each be resolved to exactly one hosted agent among its hand-off targets; or it removes a policy the org
baseline marks as required or sets a budget above an org cap. Each rejection SHALL name the offending path and
the rule it violates. All violations SHALL be reported together, not only the first.

#### Scenario: All violations are reported at once
- **WHEN** a spec names an unknown skill and also exceeds an org budget cap
- **THEN** the rejection lists both violations, each with its path

#### Scenario: An ambiguous hand-off kind is rejected
- **WHEN** a router spec allows hand-off kind `chatbot` and two of its hand-off targets are hosted chatbot agents
- **THEN** the spec is rejected, since the router could not choose between them

#### Scenario: An external hand-off target is rejected
- **WHEN** a router spec's hand-off target is a registered agent whose runtime is `external`
- **THEN** the spec is rejected, since the hosted runtime cannot invoke an external agent

### Requirement: Specs have a stable content hash and a published schema
The system SHALL compute a content hash over a spec's canonical form, so that formatting, key order and the choice
of YAML or JSON do not change the hash, and SHALL expose the `harness/v1` JSON Schema at a stable API path and as a
file in the repository, generated from the same definition the validator uses.

#### Scenario: Reformatting does not change the hash
- **WHEN** a spec is re-indented and its keys reordered without changing any value
- **THEN** its content hash is unchanged

#### Scenario: The schema can validate a spec offline
- **WHEN** an author validates a spec file against the published JSON Schema with any standard validator
- **THEN** structural errors are reported without contacting the platform, and the platform's own structural
  validation agrees

### Requirement: A spec may declare how the agent escalates to a person
An AgentSpec MAY declare an `escalation` block with:
- `destinations`: the org-baseline destination ids the agent may hand off to (at least one);
- `release`: the personal-data types the agent may release unredacted (empty by default);
- `fallback_reply`: the reply used when a hand-off is denied or cannot be delivered;
- `tool`: whether the built-in `handoff_to_human` tool is offered to the agent's model (default `true`).

Validation SHALL reject:
- a destination not declared in the org baseline;
- an unknown PII type;
- an `escalation` block with no destinations;
- an `escalation` block on a spec whose driver is `router`: a router coordinates and always hands a request to one
  of its targets; the target decides whether a person is needed.

A spec without an `escalation` block SHALL behave exactly as today. When the tool is offered, the model SHALL be
able to call it with a destination id, a reason and a summary, and the call SHALL be decided as a hand-off. The tool
SHALL be offered to single-shot agents and pipeline `llm` steps only. A pipeline `llm` step's prompt MAY use `{history}`, the
conversation so far as stored (redacted); tool-step arguments SHALL NOT.

When a router hands a request to a target, the platform SHALL give the target the customer's original request and
the conversation so far for the target's hand-off payload, in memory only. The target's model and stored turn SHALL
still see only the redacted text.

#### Scenario: A help-center agent may escalate to billing
- **WHEN** a QA agent's spec declares `escalation: {destinations: [billing-support], release: [person, email]}`
- **THEN** the spec validates, and the agent's answering model is offered `handoff_to_human` with
  `billing-support` as the only destination

#### Scenario: A pipeline step reads the conversation
- **WHEN** a pipeline `llm` step's prompt contains `{history}` and the customer's conversation holds a person's reply
- **THEN** the step's prompt contains that conversation, with the reply marked `[Reply from billing-support]`

#### Scenario: The conversation is never a tool argument
- **WHEN** a pipeline tool step's `arguments` contain `{history}`
- **THEN** the spec is rejected at that argument with `template_variable`

#### Scenario: A router may not escalate
- **WHEN** a spec whose driver is `router` declares an `escalation` block
- **THEN** the spec is rejected at `escalation` with `escalation_on_router`

#### Scenario: A routed target releases what the customer wrote
- **WHEN** a router hands "I'm Priya Sharma, charged twice, priya.sharma@example.com" to its QA target, and the
  target escalates to `billing-support`, which accepts `[person, email]`
- **THEN** the delivered payload contains the name and the email, while the target's stored input and its model's
  messages show `[REDACTED_PERSON]` and `[REDACTED_EMAIL]`

#### Scenario: An undeclared destination is rejected
- **WHEN** a spec's `escalation.destinations` names `legal-desk`, which the org baseline does not declare
- **THEN** the spec is rejected at `escalation.destinations[0]`
