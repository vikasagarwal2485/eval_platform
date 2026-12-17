# Spec Delta

## MODIFIED Requirements

### Requirement: The gateway returns the decision to the agent
For every external call it lets through, the gateway SHALL return the control plane's decision in response headers:
- the decision, its ledger id and the enforcement mode (and, in monitor mode, the decision enforce would have made);
- the data classification and the reasons for it, in the same form a hosted trace uses;
- the model a substitution replaced;
- each redaction the decision applied, as hook, policy id, source (`org` or `agent`), personal-data or pattern type
  and count. It SHALL NOT include any matched or replaced text.

The agent SDK SHALL record these on the call's span, with the same classification attribute names a hosted trace
uses, and the turn's strictest classification on its root span. It SHALL record the redactions as one span
attribute. The platform's tool and route endpoints SHALL return their redactions in the same form, and the SDK
SHALL record them on the tool's and route's spans.

#### Scenario: A confidential call's trace shows why
- **WHEN** an external chatbot's message contains an email address and is classified `confidential`
- **THEN** its `chat <model>` span and its turn's root (`invoke_agent <agent>`) span carry `harness.data_classification = confidential` and
  `harness.data_classification.reasons = agent,policy:pii-confidential`, and the chat span carries the decision
  and its ledger id

#### Scenario: A redaction is visible on the trace without its content
- **WHEN** an external agent's active revision redacts `email` and `person` on `pre_model`, and the agent sends
  "I am Maria, mail me at maria@xyz.com"
- **THEN** the call's `chat <model>` span carries a redactions attribute naming `pre_model`, `request-pii`,
  source `agent`, `email` 1 and `person` 1, and no span attribute contains "Maria" or the email address

## ADDED Requirements

### Requirement: The gateway records what the model received
When tracing is configured on the gateway, it SHALL record one span for each external call it decides, in the
agent's own trace, using the trace context the agent sends. The span SHALL carry:
- the decision, its ledger id and mode;
- the redaction counts and the governance revision;
- the data classification;
- the messages exactly as forwarded to the provider, after any redaction or substitution, in the GenAI
  `gen_ai.input.messages` form.

A refused call's span SHALL carry the decision and its reason and no messages, because nothing reached a model. The
gateway SHALL return the span's id to the agent. The agent SDK SHALL send its turn's trace context on each gateway
call, and SHALL link its own chat span to the gateway's span. Recording the messages SHALL be switchable off on the
gateway, without removing the span. Tracing SHALL never fail a call.

#### Scenario: The redacted messages are on the trace
- **WHEN** support-agent's active revision redacts `email` and `person` on `pre_model`, and the agent sends "I am
  Maria, mail me at maria@xyz.com"
- **THEN** the agent's trace contains a gateway span whose `gen_ai.input.messages` holds "I am [REDACTED_PERSON],
  mail me at [REDACTED_EMAIL]" and the redaction counts, the agent's chat span links to it, and no span holds
  "Maria" or the address

#### Scenario: A refused call records no messages
- **WHEN** the control plane denies an external call
- **THEN** the gateway span records `deny` with its reason and has no `gen_ai.input.messages`

