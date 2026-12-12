# agent-harness-connectors Specification

## Purpose

Gives hosted agents governed access to external tools through platform-registered connectors, so that which tools
an agent can reach, with which credentials, is decided centrally and enforced by the runtime rather than by the
agent definition alone.

## Requirements

### Requirement: Connectors are registered platform resources
The system SHALL let an operator register a connector with a unique name, a transport (`mcp_stdio`: a command,
arguments, a working directory and an interpreter choice; or `mcp_http`: a URL), an allowlist of tool names, an
optional map of environment-variable references for credentials, a timeout, and an enabled flag. The system SHALL
let an operator list, view, update, disable and delete connectors, and SHALL be able to list the tools a connector
actually exposes, by asking it.

#### Scenario: Registering an MCP stdio connector
- **WHEN** an operator registers the existing routing-mapping server as an `mcp_stdio` connector, with its module,
  working directory and the agents' interpreter
- **THEN** the connector is stored, and listing its tools shows `resolve_route`

#### Scenario: A connector in use cannot be deleted
- **WHEN** an operator deletes a connector that an active or staged revision names
- **THEN** the deletion is rejected, naming the agents that use it

### Requirement: Connector credentials are only environment references
A connector's credentials SHALL be given only as references to environment variables of the platform's own
process, and SHALL be resolved only when the connector is started or called. The system SHALL reject a connector
definition containing a literal secret value where a reference is expected, and SHALL never return a resolved
credential in any API response, log, span or run record.

#### Scenario: A literal secret is rejected
- **WHEN** a connector definition gives a credential as a literal string rather than an environment reference
- **THEN** the definition is rejected with an error explaining that only environment references are accepted

#### Scenario: A credential never appears in telemetry
- **WHEN** a connector configured with a credential reference is called during a turn
- **THEN** neither the recorded tool span nor the run record contains the resolved credential

### Requirement: Tool calls are mediated by the runtime
A hosted agent SHALL be able to call a tool only when its spec names the connector, the tool is on both the
connector's allowlist and the spec's own list for that connector, the connector is enabled, and the org baseline
allows the connector. The runtime SHALL make every tool call itself, applying the `pre_tool` and `post_tool`
policies, the tool-call budget and the connector's timeout. It SHALL record every tool call as a tool span with
the tool's name, arguments and result, or its error, except a router's routing-rules lookup, which is recorded as part
of its `routing` span (whose output is the routing decision), exactly as the reference router script records it.

#### Scenario: A disabled connector fails the turn
- **WHEN** a turn reaches a tool step whose connector has since been disabled
- **THEN** the step fails, the turn ends with status `error` naming the disabled connector, and no tool is called

#### Scenario: A tool not on the allowlist is never called
- **WHEN** a spec or routing decision tries to call a tool that is missing from the connector's allowlist
- **THEN** the call is refused before reaching the connector, and the refusal is recorded as a deny decision

#### Scenario: A slow tool times out
- **WHEN** a tool call exceeds its connector's timeout
- **THEN** the call is cancelled, the step fails with a timeout error, and the turn ends with status `error`

### Requirement: Connector processes are isolated from the platform process
An `mcp_stdio` connector SHALL run as a separate process, with a working directory and environment limited to
what its definition names plus the resolved credential references. A connector process crash SHALL fail only the
tool call in progress, never the platform process. A crashed connector SHALL be restarted on its next use.

#### Scenario: A crashing connector fails one call only
- **WHEN** an `mcp_stdio` connector process exits during a tool call
- **THEN** that tool call fails, the turn ends with status `error`, the platform keeps serving, and the next turn
  that uses the connector starts it afresh
