# Proposal

## Why

The Test console checks an external agent's live or staged governance revision, but a run leaves almost nothing
behind:
- **Process details are lost.** Who ran it, which revision was requested, the system prompt and skills, and the
  process status and stderr exist only in the HTTP response, and are gone once the page is left.
- **Test turns are hard to find.** They are listed only under the Conversations *Test console* filter, without the
  revision, usage or decision columns.
- **A router's hand-off children escape the test.** They present the router's own grant, which is rejected as
  foreign. So they run as live traffic, get evaluated, and are not linked to the run.

A hosted agent has a run ledger (the **Runs** tab) for exactly this. External agents need the same view to trust a
staged revision before promoting it.

## What Changes

- **Each Test console run is persisted as an external test run.** It records:
  - the actor;
  - the revision requested (`live` or `staged`) and the governance revision it resolved to;
  - the input, system prompt and skills;
  - the process status, return code and stderr (truncated);
  - its start and end;
  - the turns it produced.

  The row is written before the spawn starts and finished when it returns. A run left `running` by a backend
  restart is closed as `abandoned`.
- **Turns are linked to their run through the grant.** A test grant belongs to a run, and an ingested turn records
  the grant that made it test traffic. This replaces today's "test turns created since the spawn started" query.
- **New API endpoints:**
  - `GET /api/agents/{id}/test-runs` lists runs, newest first, each with a summary: status, revision, model and tool
    calls, tokens, and decision counts by outcome.
  - `GET /api/agents/{id}/test-runs/{run_id}` returns one run with each turn's answer, output findings, decisions
    and trace id.
  - `POST /api/agents/{id}/test-runs` also returns the new `run_id`.
- **A Runs tab for external agents,** laid out like the hosted run ledger:
  - a table of runs;
  - `?tab=runs&run=<id>` opens one run, showing its input, prompt and skills, the process outcome, and per turn the
    answer, output findings, the decisions table and the trace.

  The Test console links each result to its run.
- **Hand-off children of a router stay in the test.** For a router's run, the platform issues one grant per
  hand-off target the flavor uses. Each grant is bound to that child and to the child's active revision, and is
  passed through the environment next to the child's credentials. The reference router gives each child its own
  grant and never forwards its own. The children's turns are therefore test traffic, not evaluated, and appear in
  the run as hand-off turns.
- **Specs catch up with UI changes already made in the working tree:**
  - the Playground tab is gone: a Playground is enabled under Agent settings and used from the Test console, which
    takes a system prompt and skills;
  - a hosted Test console run can replace its revision's system prompt and skills, as test traffic.

## Capabilities

### New Capabilities
- `external-agent-test-runs`: covers:
  - persisted Test console runs of external agents;
  - linking a run to its turns, including hand-off children, through grants;
  - the list and detail API;
  - the external Runs tab.

### Modified Capabilities
- `agent-playground`:
  - the spawn result is shown in the Test console and kept in the agent's Runs, replacing "streams live to the
    playground page";
  - eligibility (flavor selection) is set from Agent settings.
- `reference-agents`: the reference router passes each hand-off child that child's own test grant, and never
  forwards its own.
- `agent-harness-runtime`: a hosted Test console invocation may replace the revision's system prompt and skills,
  and is then always test traffic.

## Impact

- **Backend:**
  - **Data:** migration `0032`, which adds:
    - an `external_test_run` table;
    - `control_test_grant.test_run_id`;
    - `agent_turn.test_grant_id`.
  - **Code:**
    - `app/api/agents.py`: the test-run endpoints;
    - `app/control/test_grants.py`: grant issue and check, carrying the run;
    - `app/core/ingest_apply.py`: records the turn's grant;
    - `app/core/playground_spawn.py`: hand-off grant environment variables;
    - a startup sweep for `running` rows.
- **Reference agents:** `agents/classifier_router_agent.py`, the `_child_env` hand-off grant.
- **Frontend:**
  - an external `Runs` tab (new `ExternalRunLedger`);
  - a decisions table shared with the Test console;
  - the Test console links each result to its run.
- **Docs:** README (Test console and Runs for external agents).
- **Dependencies:**
  - Builds on `add-external-agent-policy-specs` (test grants, test traffic, governance revisions), which is not
    archived yet. Archive that change first, or apply this one after it.
  - No new packages.
- **Non-goals:**
  - re-running a past test run;
  - testing a hand-off child's staged revision from the router's run (test the child from its own console);
  - a retention policy separate from the agent's (runs are deleted with the agent).
