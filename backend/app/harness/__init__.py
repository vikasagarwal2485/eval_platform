"""The config-first agent harness (`add-config-first-agent-harness`).

Hosted agents are configuration, not code: a `harness/v1` spec (`spec.py`) is validated structurally and against
platform state (`validate.py`), stored as immutable revisions (`governance.py`), and executed by one runtime
(`runtime.py`) whose `RunContext` (`context.py`) is the single chokepoint every model call, tool call, policy
decision and budget check goes through. Turns are recorded through the same ingest path external agents use
(`recorder.py`), so evaluation and monitoring treat hosted and external agents identically.

Package layout (design.md, "Architecture"):

- `spec.py`, `templating.py`, `hashing.py`, `validate.py` - the spec document
- `policies/` - the policy engine and built-in policy types; `budgets.py` - the per-turn budget meter
- `org_policy.py` - the org baseline and its compliance report
- `model_client.py`, `connectors.py` - gateway-only model access and governed MCP tool access
- `recorder.py`, `history.py`, `context.py`, `runtime.py`, `drivers/` - execution
- `governance.py`, `gate.py`, `audit.py` - revisions, evaluation gates, the audit log

The repository's top-level `harness/` directory holds data only: reference specs, the published JSON Schema,
the shipped org baseline and the reference knowledge-base connector.
"""
