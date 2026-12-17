# Proposal: Versioned governance specs for external agents

## Why

External agents are governed only by the org baseline. Their own governance settings (data classification,
enforcement mode, policy fallbacks, connector allowlist) are edited in place in Agent settings, with no review step,
and they cannot declare policies of their own. A hosted agent can declare a `request-pii` policy that redacts
personal data before every model and tool call. An external agent doing the same job (for example `support-agent`
next to `help-center-qa-hosted`) sends that data to its model unredacted. The control plane already runs the policy
engine on every external model, tool and route call, but always with an empty agent policy list. This change gives
external agents the same policy language, the same draft -> staged -> promoted lifecycle and one control plane.

## What Changes

- **External agents get a versioned governance spec.** It holds the data classification, enforcement mode, policy
  fallbacks, allowed connectors, agent policies and per-turn budgets. Each change creates an immutable, numbered
  revision that moves draft -> staged -> active, with rollback to a retired revision, as hosted specs do. Every
  lifecycle step is audited. Promotion has no evaluation gate in this change.
- **Agent policies are enforced by the control plane.** The org baseline's policies run first, then the agent's, at
  the hooks the platform sits on:
  - `input` and `pre_model` on model calls through the gateway;
  - `pre_tool` and `post_tool` on connector tool calls;
  - `input` on catalog routes.

  The policy types and validation are the same as in hosted specs. An agent can add policies to the org baseline but
  never weaken it.
- **An `output` policy on an external agent is audit only, and labelled so.** The platform checks the final answer
  when the turn is reported. It records the finding, can redact the stored copy and flags the turn, but cannot stop
  the user from seeing the answer. The spec editor and the turn page say "audit only". A `post_model` policy is
  rejected for external agents with a clear reason.
- **Redaction counts are visible on traces, never content.** The gateway, the tool endpoint and the route endpoint
  return which policies redacted what (policy id, hook, personal-data type and count). The SDK records these on the
  call's span, so an owner can confirm a redaction without the trace holding any message text.
- **BREAKING (UI and API): the Data governance section leaves Agent settings.** An external agent's governance is
  edited only through its spec, in a new Governance spec tab with revisions, a diff, stage, promote and rollback.
  The settings PATCH no longer accepts the governance fields. Registration still takes them and creates revision 1.
  Declared models, hand-off agents, evaluators and kind stay in Agent settings.
- **External agents get the Test console.** It spawns the agent's real script, as the Playground does, against the
  **live or staged** revision. The platform issues a short-lived **test grant** for each test spawn. Only a call
  carrying a valid grant is decided with the staged revision, so an agent can never pick a staged (possibly looser)
  spec by itself. Test turns are marked test traffic and are not evaluated, labelled or counted in live statistics.
- **Migration:** every existing external agent gets an active revision 1 built from its current governance settings,
  with no agent policies, so no behaviour changes on upgrade.

## Capabilities

### New Capabilities
- `external-agent-governance-specs`: an external agent's versioned governance spec. Covers its contents and
  validation, the revision lifecycle (draft, staged, active, retired; rollback; audit), which hooks are enforced and
  which are audit only, the Governance spec tab, the Test console with test grants and test traffic, and the
  migration of existing agents.

### Modified Capabilities
- `agent-control-plane`:
  - external model calls apply the agent's active-revision policies and budgets after the org's;
  - connector tool calls take the allowlist from the active revision and apply `pre_tool`/`post_tool` policies;
  - an external router's route applies the agent's `input` policies;
  - decisions record the revision they were made under and whether a test grant selected it.
- `agent-registry`: an external agent's governance settings move from directly editable fields into its versioned
  spec. Registration creates revision 1; Agent settings no longer edits them.
- `agent-llm-gateway`: the gateway returns the policy redactions of a decision in a response header, and the SDK
  records them on the call's span.
- `trace-ingestion`: an external turn's reported output is checked against `output` policies at ingest (audit only),
  and turns reported under a test grant are recorded as test traffic, never evaluated.

## Impact

- **Backend:**
  - a new external governance spec model and its validation, reusing the harness `Policy` types and budgets;
  - revisions reuse `agent_spec_revision` (or a sibling table) and the governance lifecycle;
  - `app/control/service.py`, `tools.py` and `routing.py` pass the agent's policies to `PolicyEngine`;
  - `app/control/budgets.py` applies the agent's budgets within the org caps;
  - a test-grant store and its check;
  - an `output` audit at ingest (`app/core/ingest_apply.py`);
  - a test-traffic marker on `agent_turn`, excluded from the evaluation worker, the improvement loop, quality
    statistics and the live feed;
  - an Alembic migration that creates revision 1 for every external agent;
  - the settings and registration APIs.
- **Gateway:** `gateway/control_guard.py` forwards the test-grant header to the decision service and returns the
  redactions header.
- **SDK:** `agents/eval_agent_sdk` sends the test grant (from the spawn environment) on gateway, tool, route and
  ingest calls, and records the redactions attribute on chat, tool and route spans.
- **Frontend:**
  - a Governance spec tab for external agents (editor, revisions, diff, lifecycle);
  - Data governance removed from Agent settings;
  - the Test console enabled for external agents, with a live/staged selector;
  - "audit only" labels on `output` policies and findings.
- **Unchanged:**
  - hosted agents' behaviour;
  - the org baseline's precedence;
  - the control plane's fail-closed rule;
  - agents that bypass the gateway remain only detectable through turn reconciliation.
