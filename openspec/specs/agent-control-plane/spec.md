# agent-control-plane Specification

## Purpose

One control plane that decides, for every model call, tool call and route of every agent (hosted or external),
the request's data classification, whether its provider is allowed, which org policies and budgets apply, and
records each decision, so the same rules govern every agent whichever team built it and wherever it runs.

## Requirements

### Requirement: A classification names the personal-data types that raised it
When a `pii` policy raises a request's classification, the decision SHALL record which personal-data types it found
(for example `person`, `address`, `email`), and SHALL NOT record the detected values. The types SHALL appear:
- in the decision ledger's classification reasons;
- on a hosted turn's root span, as `harness.data_classification.pii_types`;
- on an external agent's governed call span and root span, under the same attribute.

A request whose classification came from no `pii` policy SHALL carry no types.

#### Scenario: An external chatbot's trace names the type, not the value
- **WHEN** an external chatbot sends "I am Alberto and i got charged twice in last invoice ABC-202611" and the org's
  `pii-confidential` policy lists `person`
- **THEN** its trace has `harness.data_classification.reasons = agent,policy:pii-confidential` and
  `harness.data_classification.pii_types = person`, and no span, header or ledger row contains "Alberto"

#### Scenario: Hosted and external agree
- **WHEN** a hosted agent and an external agent with the same classification and baseline receive the same request
  containing a name and an email address
- **THEN** both decisions record the types `email,person` and the same level and reasons

### Requirement: Both runtimes get the same decision for the same request
The control plane SHALL decide each model call of a hosted agent and of an external agent with one set of rules:
- the request's data classification;
- the org baseline's `allowed_providers` for that classification;
- the agent's policy fallback;
- the org's `pii` and `pattern_guard` policies;
- the org's per-turn budget caps.

Two calls with the same agent classification, caller label, message content, model and baseline SHALL get the same
decision, classification and reasons, whichever runtime made them.

#### Scenario: A confidential request gets the same decision from either runtime
- **WHEN** a hosted chatbot and an external chatbot, both `internal` with an Azure model and a local policy
  fallback, each receive a request containing an email address, under a baseline that allows only local
  providers for `confidential`
- **THEN** both calls are classified `confidential` with the reason naming the PII policy, both are substituted to
  the local fallback, and neither request reaches Azure

#### Scenario: Hosted behaviour is unchanged
- **WHEN** the hosted reference and parity cases run after the control plane is introduced
- **THEN** their outputs, recorded events, span attributes, policy decisions and spec hashes are identical to those
  before this change

### Requirement: An external agent's model call is classified and checked before it is sent
For each model call of an external agent, the control plane SHALL take the strictest of:
- the agent's registered classification;
- a classification the caller declares on the call, which can only raise it;
- the `classify_as` of every org policy matching the call's user and tool messages.

The control plane SHALL then check the provider of the addressed model against `allowed_providers` for that
classification. A disallowed call SHALL be sent to the agent's policy fallback for that model when that fallback
is allowed, and SHALL be refused otherwise. No content of a refused call SHALL reach any provider. A refusal SHALL
name the provider, the classification and the reason.

#### Scenario: An external call falls back locally
- **WHEN** an external agent's `default` model is an Azure deployment with a local policy fallback, and a call's
  messages contain a phone number
- **THEN** the call is answered by the local fallback, and the decision records `substitute`, the classification
  `confidential` and the policy that raised it

#### Scenario: An external call without a fallback is refused
- **WHEN** the same agent has no policy fallback
- **THEN** the call is refused with a reason naming the Azure provider and `confidential`, and nothing is sent to
  Azure

#### Scenario: A caller can only make a call stricter
- **WHEN** an `internal` external agent declares `public` on a call, and separately `restricted`
- **THEN** the first call stays `internal` with `public` recorded as ignored, and the second is `restricted`

### Requirement: Org policies and per-turn budgets apply to external model calls
The org baseline's `input` and `pre_model` policies SHALL apply to an external agent's outgoing messages, followed by
the `input` and `pre_model` policies of the governance revision the call is decided under (its active revision,
or its staged revision under a valid test grant):
- a `deny` refuses the call;
- a `redact` replaces the matched text before the call is sent, and the next policy sees the redacted text.

The agent's policies SHALL NOT be able to undo or skip an org policy's effect.

When a call identifies its turn, per-turn limits on model calls, tokens and cost SHALL apply across that turn's
calls. Each limit SHALL be the revision's budget when it declares one, bounded by the org baseline's cap, and
otherwise the org's cap. A call that would exceed a limit SHALL be refused with the reason `budget_exceeded`.

#### Scenario: A redacting policy changes what the provider sees
- **WHEN** the org baseline has a `pii` policy with action `redact` on `pre_model`, and an external agent sends a
  message containing a card number
- **THEN** the provider receives the message with the card number replaced, and the decision records the redaction

#### Scenario: An agent policy redacts what the org policy only classifies
- **WHEN** the org baseline classifies personal data as `confidential` and the agent's active revision has a
  `pre_model` `pii` redaction for `email` and `person`, and the agent sends "I am Maria, mail me at maria@xyz.com"
- **THEN** the call is classified `confidential`, the model receives the message with the name and email replaced,
  and the decision records both the org classification and the agent's redaction

#### Scenario: A turn's call cap is enforced
- **WHEN** the org caps LLM calls at 5 per turn and an external agent makes a sixth call in the same turn
- **THEN** the sixth call is refused with `budget_exceeded` and is not sent

#### Scenario: An agent budget tighter than the org cap
- **WHEN** the org caps model calls at 50 per turn, the agent's active revision declares 4, and the agent makes a
  fifth call in the same turn
- **THEN** the fifth call is refused with `budget_exceeded`, naming the agent's budget

### Requirement: Enforcement mode decides whether external decisions apply
Each external agent SHALL have an enforcement mode, `enforce` or `monitor`.
- **In `enforce`**, decisions SHALL apply.
- **In `monitor`**, every call SHALL be sent as requested, while the decision it would have received is recorded.

The org baseline SHALL set a minimum mode for external agents, and no agent SHALL be set below it. Raising the
minimum to `enforce` while a monitored agent has would-deny decisions in the last 7 days SHALL be refused unless
the operator accepts that impact.

#### Scenario: A monitored agent is observed, not blocked
- **WHEN** an external agent in `monitor` mode makes a call that `enforce` would refuse
- **THEN** the call is sent unchanged, and the decision is recorded as mode `monitor`, would-decision `deny`, with
  its reason

#### Scenario: Raising the floor shows its impact first
- **WHEN** an operator sets the minimum external enforcement to `enforce` while a monitored agent had would-deny
  decisions this week
- **THEN** the change is refused, listing that agent and its would-deny count, until the operator accepts the
  impact

### Requirement: The control plane fails closed for enforced agents
When the gateway cannot get a decision for an enforced external agent's call, the call SHALL be refused with the
reason `control_plane_unavailable`, and nothing SHALL be sent. A call of an agent in `monitor` mode SHALL be
sent, and the failure recorded.

#### Scenario: The decision service is down
- **WHEN** the decision service does not answer within its timeout for an enforced agent's call
- **THEN** the call is refused with `control_plane_unavailable` and no provider receives it

### Requirement: External routers route through the shared task catalog
The control plane SHALL let an external router resolve a route from the same shared task catalog hosted catalog
routers use:
- the same guards, intents, kind binding and difficulty producers;
- its classification and routing calls governed like any of the router's model calls.

The response SHALL include the action, the target kind, the intent, the difficulty and the request's data
classification, so the router can pass the classification to the agent it hands off to. When the org baseline
requires catalog routing, a router-kind agent of either runtime that routes any other way SHALL be reported as not
compliant.

#### Scenario: An external router gets the same route as a hosted router
- **WHEN** an external router and a hosted catalog router, with the same models and catalog version, route the
  same request
- **THEN** both get the same action, target kind and intent, and both decisions are recorded against the catalog
  version

#### Scenario: The child inherits the router's classification
- **WHEN** an external router routes a `confidential` request and hands it off to an external chatbot, passing the
  classification it received
- **THEN** the chatbot's calls are classified at least `confidential`, with the reason `caller`

### Requirement: External agents use registered connectors through the control plane
The control plane SHALL let an external agent call a tool of a registered connector when the tool is allowed by:
- the connectors of the governance revision the call is decided under;
- the org's allowed connectors;
- the connector's own tool allowlist.

The org baseline's `pre_tool` policies, then the revision's, SHALL apply to the tool's arguments before the
connector is called. The org's `post_tool` policies, then the revision's, SHALL apply to the result before it is
returned. A `deny` refuses the call or withholds the result; a `redact` replaces the matched text.

The connector's credentials SHALL be resolved by the platform and SHALL never be returned to the agent. Every call
SHALL be recorded. A tool outside any of the three allowlists SHALL be refused without the connector being
contacted.

#### Scenario: A permitted tool call
- **WHEN** an external agent whose active revision allows `kb-search` calls its `search` tool
- **THEN** the platform calls the connector, returns the result, and records the call against the agent and turn

#### Scenario: A tool outside the allowlist
- **WHEN** the same agent calls a connector not allowed by its active revision
- **THEN** the call is refused naming the allowlist, and the connector is not contacted

#### Scenario: Tool arguments are redacted before the connector sees them
- **WHEN** the agent's active revision has a `pre_tool` `pii` redaction and the agent searches `kb-search` with a
  query containing an email address
- **THEN** the connector receives the query with the email replaced, and the decision records the redaction

#### Scenario: An agent discovers the tools it may call
- **WHEN** an external agent asks the platform for its connector tools
- **THEN** it receives each tool allowed by all three allowlists, with its description and input schema, and no
  other tool

### Requirement: Every decision is recorded and explainable
The control plane SHALL record every model, tool, route and human hand-off decision of both runtimes, and every
person's reply to a hand-off, with:
- the agent, runtime, turn and session;
- the model, provider or tool, or for a hand-off the destination and channel;
- the decision (and, in monitor mode, the would-decision);
- the classification and every reason for it;
- the policies applied, each with its source (`org` or `agent`), the baseline version and the enforcement mode;
- for a hand-off, the personal-data types released and withheld, each with its basis (destination, agent or org
  policy), and never their values;
- for a reply, the destination, the conversation and turn it joined, and the personal-data types redacted from the
  stored copy;
- for an external agent, the governance revision the decision was made under, and whether a test grant selected
  it or was rejected.

An operator SHALL be able to list an agent's decisions, filtered by kind (`model`, `tool`, `route`, `handoff`, `handoff_reply`),
decision, classification and time, and see why each was made.

#### Scenario: An operator explains a refusal
- **WHEN** an operator opens a refused call of an external agent
- **THEN** it shows the classification `confidential` from policy `pii-confidential`, the disallowed provider, the
  baseline version, the governance revision, and that no fallback was declared

#### Scenario: A decision names the revision and the grant
- **WHEN** an operator opens a decision made during a Test console run against staged revision 3
- **THEN** it shows revision 3 and that a valid test grant selected it

#### Scenario: An operator answers the audit question
- **WHEN** an operator lists an agent's `handoff` decisions for last month
- **THEN** each row shows the destination, the decision, the released and withheld personal-data types and the
  turn, so it is clear which personal data went to which destination

### Requirement: Each external agent has a visible governance status
The platform SHALL show each external agent's governance status over the last 7 days:

| Status | When |
|---|---|
| `governed` | every model call its turns reported was decided by the control plane |
| `monitored` | the agent is in monitor mode |
| `ungoverned` | a turn reported model calls the control plane never saw, or a router handed off without a catalog route while catalog routing is required |
| `unknown` | it has no turns |

Hosted agents SHALL always be shown as `governed`.

#### Scenario: A direct provider call is exposed
- **WHEN** an external agent reports a turn with two model calls and the control plane decided neither
- **THEN** the turn is marked `ungoverned`, and the agent's status is `ungoverned` on the Agents list

### Requirement: An external router's route applies the agent's input policies
When an external router asks the control plane for a route, the org baseline's `input` policies, then the `input`
policies of the router's governance revision, SHALL apply to the request text before it is classified and routed. A
`deny` SHALL refuse the route. A `redact` SHALL route the redacted text. The route's decision SHALL record the
policies applied.

#### Scenario: A pattern guard refuses a route
- **WHEN** the router's active revision has an `input` `pattern_guard` that denies "project falcon", and the router
  routes a request mentioning it
- **THEN** the route is refused naming the policy, and no classification or routing model is called
