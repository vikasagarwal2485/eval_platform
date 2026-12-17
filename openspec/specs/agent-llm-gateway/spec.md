# agent-llm-gateway Specification

## Purpose

Gives agent processes one shared place to reach any configured LLM provider by a routing name
scoped to a task, instead of each agent holding its own direct, hardcoded connection to a single
provider endpoint.

## Requirements

### Requirement: Task-scoped model groups
The gateway SHALL expose a named model group for each `(agent, task type)` pair it is configured
for, and SHALL route a request addressed to that name to the provider deployment configured for
it.

#### Scenario: A request reaches the configured deployment
- **WHEN** a caller sends a completion request addressed to a configured model group name
- **THEN** the gateway routes the request to the provider deployment configured for that group
  and returns that deployment's response

#### Scenario: An unconfigured group name is rejected
- **WHEN** a caller sends a completion request addressed to a model group name that is not
  configured
- **THEN** the gateway rejects the request with an error identifying the unknown group, rather
  than guessing a deployment to use

### Requirement: Gateway-held provider credentials
The gateway SHALL hold the credential for each configured provider deployment itself, read from
its own environment, and SHALL never require or accept a caller-supplied provider credential for
a routed request. A caller authenticates to the gateway with a gateway-issued credential scoped
to the model groups it may use.

#### Scenario: A caller reaches a provider without holding its credential
- **WHEN** an agent process sends a request through the gateway using only its gateway-issued
  credential
- **THEN** the request reaches the underlying provider using a credential the agent process never
  held

#### Scenario: A credential scoped to other groups is rejected
- **WHEN** a caller presents a gateway-issued credential that is not scoped to the model group a
  request addresses
- **THEN** the gateway rejects the request without routing it to any provider

### Requirement: No silent deployment substitution
When the gateway cannot reach the provider deployment configured for a model group, it SHALL
return an error to the caller rather than silently substituting a different deployment, unless the
caller's request explicitly names a fallback model group to use for that call.

#### Scenario: An unreachable deployment surfaces as an error
- **WHEN** the provider deployment configured for a model group is unreachable and the request
  does not name a fallback group
- **THEN** the gateway returns an error to the caller rather than routing the request to an
  unrelated deployment

#### Scenario: A configured fallback is used and is visible to the caller
- **WHEN** the primary deployment for a model group is unreachable and the caller's request names
  a fallback model group
- **THEN** the gateway routes the request to the fallback group's deployment and the response
  identifies which deployment actually produced it

#### Scenario: A fallback is per-request, not gateway-wide
- **WHEN** a fallback is set only through the gateway's general configuration-update mechanism and
  not named on the individual request
- **THEN** the gateway is not guaranteed to apply it, so a caller that needs a fallback MUST name
  it on each request rather than relying on a gateway-wide default

### Requirement: Model groups are scoped per agent
Model group names SHALL be unique per `(agent, task type)` pair, so that a request made under one
agent's model group can never be routed to a deployment configured for a different agent's model
group of the same task type.

#### Scenario: Two agents' same-task-type groups stay isolated
- **WHEN** two different agents are each configured with a model group for the same task type
  (for example, both have a `reasoning` group)
- **THEN** each agent's requests are routed only to the deployment configured under that agent's
  own group name, never the other agent's

### Requirement: Model groups can be managed dynamically
The gateway SHALL support creating, updating and removing a model group through its own
management interface, taking effect for new requests without restarting the gateway process, in
addition to any model group defined in its static configuration.

#### Scenario: A dynamically created group routes immediately
- **WHEN** a model group is created through the gateway's management interface
- **THEN** a request addressed to that group name succeeds without the gateway process being
  restarted

#### Scenario: A dynamically removed group stops routing immediately
- **WHEN** a model group created through the gateway's management interface is removed
- **THEN** a subsequent request addressed to that group name is rejected as an unconfigured group,
  without the gateway process being restarted

#### Scenario: Static and dynamic groups coexist
- **WHEN** the gateway has both statically configured model groups and dynamically managed ones
- **THEN** requests to either kind of group are routed correctly, and managing one kind does not
  disturb the other

### Requirement: Dynamically managed credentials are never exposed in the clear
When a model group is created or updated through the gateway's management interface with a
provider credential given by environment-variable reference, the gateway SHALL resolve and store
that credential without exposing its literal value in any management-interface response.

#### Scenario: A credential given by reference is never echoed back
- **WHEN** a caller creates or updates a model group's credential using an environment-variable
  reference rather than a literal value
- **THEN** no response from the gateway's management interface contains that credential's literal
  value

### Requirement: The gateway returns the personal-data types it was told about
When the control plane's decision for an external call names personal-data types, the gateway SHALL return them in
the `x-eval-data-classification-pii-types` response header, comma-separated and sorted. The header SHALL be absent
when there are none. It SHALL never carry a detected value.

#### Scenario: A name in the request
- **WHEN** an external agent's call is classified `confidential` because a `pii` policy found a name
- **THEN** the response carries `x-eval-data-classification-pii-types: person`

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

### Requirement: The gateway serves the platform's evaluator with its own groups and key
The platform SHALL keep one gateway model group per evaluator model in use, named for the model, created on first use
and routed exactly as an agent's group for the same model reference. It SHALL hold one evaluator key:
- scoped to the evaluator groups only;
- marked as the platform's evaluation traffic;
- stored encrypted and never returned by any API;
- rotatable by an operator.

The control guard SHALL NOT decide evaluation-key calls again, because the platform applied the classification check
before choosing the evaluator. It SHALL still reject the evaluator key on any group outside its scope.

#### Scenario: The evaluator key is scoped
- **WHEN** a request with the evaluator key names an agent's model group instead of an evaluator group
- **THEN** the gateway rejects it

#### Scenario: Rotating the evaluator key
- **WHEN** an operator rotates the evaluator key
- **THEN** a new key is minted and stored, the old key stops working, and the next judge call uses the new key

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
