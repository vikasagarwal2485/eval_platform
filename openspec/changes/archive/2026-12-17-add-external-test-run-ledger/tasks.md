# Tasks

## 1. Data model

- [x] 1.1 Add Alembic migration `0032_external_test_runs`:
  - the `external_test_run` table (D1);
  - `control_test_grant.test_run_id` (FK, cascade);
  - `agent_turn.test_grant_id` (nullable);
  - a downgrade that drops them.

  Add the `ExternalTestRun` model and the two columns to `app/models.py`. Verify: a migration test upgrades from
  `0031` with existing grants and turns, and downgrades cleanly.
- [x] 1.2 `test_grants`:
  - `issue` takes `test_run_id`;
  - `check` returns the grant id;
  - add `revoke_run(run_id)`.

  Verify: unit tests for an issued grant carrying its run, and for revoking every grant of a run.
- [x] 1.3 Make `ingest_apply._traffic` return the valid grant's id, and set `agent_turn.test_grant_id` on the turn.
  Verify: an ingest test where a valid grant links the turn, and an invalid grant or no grant leaves it null.

## 2. Recording a run

- [x] 2.1 In `POST /api/agents/{id}/test-runs`:
  - after the validation and busy checks, create the run (`running`) with its grant, and commit before spawning;
  - in `finally`, set the status, return code, stderr (last 8 KB), `ended_at` and `spawn_failed`, and revoke the
    run's grants;
  - return `run_id`, and take `turn_ids` from the grant link instead of the time window.

  Verify: the API test covers a recorded run, a failed spawn kept with its stderr, a rejected request leaving no
  run, and a concurrent live turn not listed.
- [x] 2.2 Add a startup sweep that marks stale `running` runs `abandoned` and revokes their grants (D3). Verify: a
  test with one stale and one fresh `running` run.

## 3. Hand-off children

- [x] 3.1 For a router run, issue one live-mode grant per usable hand-off target (same targets as
  `_router_handoff_env`, same run and TTL). Pass each grant as `EVAL_<KIND>_AGENT_TEST_GRANT` next to that target's
  credentials. Verify: a `build_command` / endpoint test shows one grant variable per target, never on argv.
- [x] 3.2 In `agents/classifier_router_agent.py` `_child_env`:
  - set `EVAL_TEST_GRANT` to the child's grant when its variable is present;
  - otherwise drop the inherited `EVAL_TEST_GRANT`.

  Verify:
  - reference-agent tests: a child gets its own grant and never the router's;
  - a terminal run without grants is unchanged.
- [x] 3.3 End-to-end hand-off with a fake spawn: a router run whose child reports a turn under its grant. Verify:
  - the child turn is test traffic, with no evaluation queued;
  - its decisions record `valid`;
  - the run detail lists it as `handoff` with the child agent's name.

## 4. List and detail API

- [x] 4.1 `GET /api/agents/{id}/test-runs` (status filter, limit and offset, `X-Total-Count`). Compute the per-run
  summary over usage and decisions with grouped queries (D4). Verify: the "list summarises a redacting run" scenario,
  pagination and the status filter.
- [x] 4.2 `GET /api/agents/{id}/test-runs/{run_id}` returns the run and its turns (D6), and 404 for another agent's
  run. Verify: the detail test with an own turn and a hand-off turn, and the 404 test.

## 5. Frontend

- [x] 5.1 Add API types and hooks:
  - `ExternalTestRun`, `ExternalTestRunDetail`;
  - `useExternalTestRuns(agentId, filters)` and `useExternalTestRun(agentId, runId)`;
  - `run_id` on `TestRunResult`.

  Verify: `tsc` is clean.
- [x] 5.2 Extract the Test console's turn rendering as a shared `TestTurnCard` (answer, output findings, decisions
  table, trace, hand-off label and link). Verify: the existing Test console tests still pass unchanged.
- [x] 5.3 Add `ExternalRunLedger` (list table, filters, detail by `?run=`) and the `runs` tab in `EXTERNAL_TABS`.
  The Test console result links to its run. Verify:
  - component tests: the list shows a summary row, a run opens from `?tab=runs&run=<id>`, and stderr and hand-off
    turns are shown;
  - the AgentPage tab test lists Runs for external agents.

## 6. Already made in the working tree (recorded by this change's specs)

- [x] 6.1 Playground enabled under Agent settings (flavor, rotate, disable). The external Playground tab is removed.
  The Test console links to Settings when the agent is not eligible. Verify: `PlaygroundSettings.test.tsx`,
  `AgentPage.test.tsx` and `a11y.test.tsx` pass.
- [x] 6.2 The external Test console sends a system prompt and skills (`--system-prompt` / `--skill`), and an unknown
  skill is rejected with a 422. Verify: `test_governance_spec_api.py` and `governanceSpec.test.tsx`.
- [x] 6.3 The hosted invoke accepts `system_prompt` / `skills`, runs as test traffic with
  `harness.instructions.override`, and rejects an unknown skill. Verify: the `test_harness_api.py` Test console test
  and the `harness.test.tsx` override test.

## 7. Docs and end-to-end check

- [x] 7.1 README: add the external Runs tab and what a test run records (including that inputs and prompts are
  stored), and update `agents/README.md` for the hand-off grant variables. Verify: `tests/control/test_docs.py`
  passes.
- [x] 7.2 Live check:
  - run a staged test of `support-agent` and a Test console run of `classifier-router-agent`;
  - confirm both appear on Runs with correct summaries;
  - confirm the router's hand-off turn is test traffic and listed in its run, and that no evaluation was queued.

  Record the result here.
  - 2026-12-17 result:
    - **Setup.** Migration 0032 was applied at restart. Support-agent's revision 2 (`request-pii`) had been promoted
      through the UI at 04:34 and nothing was staged, so its check used the live revision; staged runs are covered
      by the API tests.
    - **support-agent**, run `4bcc8705`:
      - recorded `live · 2` by `claude`, status `ok`, with an end time;
      - list row: 1 turn, 2 model calls, 1 tool call, 1,211 tokens, `redact` 2 and `allow` 1;
      - turn 273: test traffic, every decision under revision 2 with grant `valid`, a trace present, no
        evaluation.
    - **classifier-router-agent**, run `e88e8036`, a reasoning problem:
      - router turn 274 (`own`) and hand-off turn 275 of `discovery-agent` (`handoff`), both test traffic under
        revision 1;
      - the hand-off's 4 model decisions have grant `valid`; neither turn was evaluated, and 275 is not in
        discovery-agent's live list;
      - the run sums 4 model calls, 6,242 tokens, `allow` 6.
    - **Note.** The router's own row counts 0 model calls. Its only model decision is the platform's route
      classification (group `classification`), which the per-turn usage ledger has never counted against the
      agent. That behaviour predates this change.

## 8. Live-revision runs are live traffic (D9, after the first live check)

- [x] 8.1 Migration `0033`: add `control_test_grant.traffic` and `external_test_run.traffic` (default `test`). A live
  grant links its turns but is not test traffic, and is refused for a staged revision. Ingest links a turn to its
  grant whatever its traffic. Verify: `test_external_test_runs.py`, where a live run's own and hand-off turns are live,
  listed and evaluated, a prompt override stays test, and a live grant cannot open a staged revision.
- [x] 8.2 UI shows the real traffic:
  - turn cards show `live traffic` or `test traffic`;
  - the Runs table and detail show the run's traffic;
  - the Test console explains the rule and reports it per run.

  Verify: `ExternalRunLedger.test.tsx` (the live run case) and `governanceSpec.test.tsx`.
- [x] 8.3 Live check after restart: a live-revision Test console run of support-agent shows on its Live tab and is
  evaluated, and is listed on Runs as `live`.
  - 2026-12-17 result:
    - migration 0033 applied;
    - run `bf08aa31` (live revision 2, no prompt or skills) returned `traffic: live`;
    - turn 277 is `live` and in the agent's live turn list, with one evaluation queued (pending when checked);
    - the Runs row shows `live · 2`, traffic `live`, 1 turn, 2 model calls, 1 tool call, 970 tokens, `allow` 3.
