# Spec Delta

## ADDED Requirements

### Requirement: The reference agents call models only under the control plane
Every reference agent SHALL make each of its model calls through the shared LLM gateway with its own gateway
credential, identifying its turn and any classification it received, and SHALL NOT call a model provider, a local
model server or a classifier directly. This includes the reference chatbot. A model call refused by the control
plane SHALL fail that turn visibly with the refusal's reason.

#### Scenario: The chatbot answers through the gateway
- **WHEN** the reference chatbot answers a message
- **THEN** its model call is decided by the control plane and routed by the gateway, and its turn is recorded as
  `governed`

#### Scenario: The chatbot uses the connector tools its registration allows
- **WHEN** the reference chatbot's connector allowlist includes `kb-search` and it answers a message
- **THEN** it offers the model the `search` tool, calls it through the platform when the model asks (or first,
  with `--retrieve kb-search.search`), and the turn's trace has an `execute_tool` span for the call

#### Scenario: A refused call fails the turn visibly
- **WHEN** the control plane refuses one of a reference agent's model calls
- **THEN** that turn ends in an error naming the refusal's reason, and the agent makes no direct call instead

### Requirement: The reference router routes through the shared task catalog
The reference classifier-routed orchestrator SHALL, by default, resolve each route through the control plane's
shared task catalog routing rather than its own mapping file, and SHALL pass the classification it receives to the
agent it hands off to. Its mapping-file path SHALL remain available as an explicit option, used through the
platform's registered connector rather than a locally spawned tool server; that option alone still calls the
registered classification service itself, as the parity suite requires, and is reported as bypassing the catalog
when the org baseline requires catalog routing. Hand-off targets SHALL receive their
credentials through the environment, never as command-line arguments.

#### Scenario: A route comes from the catalog
- **WHEN** the reference router handles a problem with default options
- **THEN** its route decision is recorded by the control plane against the current catalog version, and the
  hand-off target is the one the catalog names

#### Scenario: Child credentials are not on the command line
- **WHEN** the reference router hands a problem off to another agent
- **THEN** the child process's arguments contain no token or gateway credential
