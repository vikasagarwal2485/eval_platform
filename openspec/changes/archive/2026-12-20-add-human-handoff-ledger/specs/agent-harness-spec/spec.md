# Spec Delta

## ADDED Requirements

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
