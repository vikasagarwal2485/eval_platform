# Spec Delta

## MODIFIED Requirements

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
The control plane SHALL record every model, tool and route decision of both runtimes, with:
- the agent, runtime, turn and session;
- the model, provider or tool;
- the decision (and, in monitor mode, the would-decision);
- the classification and every reason for it;
- the policies applied, each with its source (`org` or `agent`), the baseline version and the enforcement mode;
- for an external agent, the governance revision the decision was made under, and whether a test grant selected
  it or was rejected.

An operator SHALL be able to list an agent's decisions, filtered by decision, classification and time, and see
why each was made.

#### Scenario: An operator explains a refusal
- **WHEN** an operator opens a refused call of an external agent
- **THEN** it shows the classification `confidential` from policy `pii-confidential`, the disallowed provider, the
  baseline version, the governance revision, and that no fallback was declared

#### Scenario: A decision names the revision and the grant
- **WHEN** an operator opens a decision made during a Test console run against staged revision 3
- **THEN** it shows revision 3 and that a valid test grant selected it

## ADDED Requirements

### Requirement: An external router's route applies the agent's input policies
When an external router asks the control plane for a route, the org baseline's `input` policies, then the `input`
policies of the router's governance revision, SHALL apply to the request text before it is classified and routed. A
`deny` SHALL refuse the route. A `redact` SHALL route the redacted text. The route's decision SHALL record the
policies applied.

#### Scenario: A pattern guard refuses a route
- **WHEN** the router's active revision has an `input` `pattern_guard` that denies "project falcon", and the router
  routes a request mentioning it
- **THEN** the route is refused naming the policy, and no classification or routing model is called
