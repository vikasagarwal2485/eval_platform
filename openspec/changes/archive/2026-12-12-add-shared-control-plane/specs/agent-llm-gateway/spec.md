# Spec Delta

## ADDED Requirements

### Requirement: The gateway returns the decision to the agent
For every external call it lets through, the gateway SHALL return the control plane's decision in response headers:
- the decision, its ledger id and the enforcement mode (and, in monitor mode, the decision enforce would have made);
- the data classification and the reasons for it, in the same form a hosted trace uses;
- the model a substitution replaced.

The agent SDK SHALL record these on the call's span, with the same classification attribute names a hosted
trace uses, and the turn's strictest classification on its root span.

#### Scenario: A confidential call's trace shows why
- **WHEN** an external chatbot's message contains an email address and is classified `confidential`
- **THEN** its `chat <model>` span and its turn's root (`invoke_agent <agent>`) span carry `harness.data_classification = confidential` and
  `harness.data_classification.reasons = agent,policy:pii-confidential`, and the chat span carries the decision
  and its ledger id

### Requirement: Every external agent's request is checked by the control plane before it is routed
Before routing any request made with an external agent's credential, the gateway SHALL obtain the control plane's
decision for it, and SHALL apply that decision:
- an allowed request is routed unchanged;
- a substituted request is routed to the fallback model group named in the decision;
- a redacted request is routed with the redacted messages;
- a refused request is rejected with the decision's reason, and nothing is sent to any provider.

Every credential the gateway issues SHALL identify its agent and runtime. A request made with a credential that
identifies no agent SHALL be refused. When no decision can be obtained, the gateway SHALL refuse the request for an
enforced agent.

#### Scenario: A refused request never reaches a provider
- **WHEN** an external agent's request is refused by the control plane
- **THEN** the gateway returns an error naming the reason and the decision, and no provider deployment receives
  the request

#### Scenario: A substituted request is answered by the fallback
- **WHEN** the control plane substitutes an external agent's request with its local fallback group
- **THEN** the gateway routes it to that group, and the response identifies the fallback deployment that answered

#### Scenario: A credential without an agent is refused
- **WHEN** a request uses a gateway credential that identifies no registered agent
- **THEN** the gateway refuses it as an unmanaged credential

#### Scenario: A hosted agent's request is not checked twice
- **WHEN** a hosted agent's runtime, which has already applied the control plane's decision, sends a request with
  its platform-held credential
- **THEN** the gateway routes it without a second decision, and records that the decision was made by the hosted
  runtime
