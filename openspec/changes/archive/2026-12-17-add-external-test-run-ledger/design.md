# Design

## Context

`add-external-agent-policy-specs` (not yet archived) introduced the external Test console. Today it works like this:
- **The endpoint** `POST /api/agents/{id}/test-runs` issues a `control_test_grant` (hashed, bound to the agent and
  optionally its staged revision). It spawns the script with `EVAL_TEST_GRANT`, revokes the grant in `finally`, and
  returns the test turns created since one second before the spawn.
- **Nothing about the run itself is stored.**
- **Ingest** (`ingest_apply._traffic`) marks a turn `traffic="test"` with its `governance_revision` when its grant
  resolves, but does not record which grant.
- **Usage** per turn is in `control_turn_usage` (`llm_calls`, `tool_calls`, `tokens`, `cost`). Decisions are in
  `control_decision` with `governance_revision` and `test_grant` (the grant result). Spans are in Tempo, reached
  through `turn.trace_id` and `TraceView`.
- **Router hand-offs:** a router flavor gets each hand-off target's credentials through `_HANDOFF_ENV_BY_KIND`
  variables. The reference router's `_child_env` copies `os.environ`, so the child inherits the router's
  `EVAL_TEST_GRANT`. The control plane then rejects it as `other_agent`: the child's turn is live traffic and gets
  evaluated.
- **Hosted agents** already have `HarnessRun` and `RunLedger` (`?tab=runs&run=<id>`).

## Goals / Non-Goals

**Goals:**
- A durable record of every external Test console run, and an exact link from a run to its turns.
- Router runs that keep their hand-off children in the test and show them.
- A Runs tab for external agents that feels like the hosted one, reusing the existing pieces: `TraceView`,
  `OutputFindings`, and the Test console's decisions table.

**Non-Goals:**
- Re-running a past run, or comparing two runs.
- Testing a hand-off child's staged revision from the router's run.
- Storing span content in the platform (traces stay in Tempo).
- A separate retention policy (runs cascade with the agent).
- Merging hosted `HarnessRun` and external test runs into one table.

## Decisions

**D1 - A separate `external_test_run` table, not `harness_run`.**

| Column | Notes |
|---|---|
| `id` | 32-hex uuid |
| `agent_id` | FK, cascade |
| `actor` | |
| `requested_revision` | `live` \| `staged` |
| `revision_id`, `governance_revision` | the revision it resolved to |
| `input` | |
| `system_prompt` | nullable |
| `skills` | JSON |
| `status` | `running` \| `ok` \| `error` \| `timeout` \| `spawn_failed` \| `abandoned` |
| `returncode` | |
| `stderr` | truncated to 8 KB |
| `started_at`, `ended_at` | |

*Alternative:* reuse `harness_run`. It is shaped around one hosted turn (spec hash, spans JSON, single
input/output, difficulty and tier columns). An external run is a process that yields zero or more turns, possibly
of several agents. Reusing it would muddle both ledgers.

**D2 - Link turns through grants.**
- `control_test_grant.test_run_id` is a FK to the run, with cascade.
- `agent_turn.test_grant_id` is set at ingest when the grant is valid; `_traffic` already resolves it, so it
  returns the grant id as well.
- A run's turns are those whose grant belongs to the run.

This is exact, so concurrent live turns are excluded, and it covers hand-off children of other agents for free.
*Alternative:* keep the time window plus agent id. It is racy, and cannot see children.

**D3 - Write before spawning, finish in `finally`, sweep at startup.**
- The run row is committed as `running` before the spawn, together with its grants.
- `finally` sets the status (from `SpawnResult`, or `spawn_failed` from `SpawnError`), the return code, the stderr
  and `ended_at`, and revokes all of the run's grants.
- `AgentBusy` and the validation errors return before the row is created, so they leave no record.
- At startup (in `lifespan`), runs still `running` whose `started_at` is older than the agent's spawn timeout plus
  30 s are marked `abandoned`, and their grants are revoked.

**D4 - The summary is computed at read time.**
The list aggregates over the turns of the runs on the page, in two grouped queries keyed by turn external id:
- `control_turn_usage`: sums of `llm_calls`, `tool_calls` and `tokens`;
- `control_decision`: counts by `decision`, excluding evaluation-runtime rows.

Nothing derived is stored, so a late ingest or a reconcile is always reflected. Pages are capped at 100 runs.

**D5 - Hand-off grants.**
- **Issuing:** when the agent is a router, the endpoint resolves the same targets `_router_handoff_env` uses. It
  issues one grant per target, with `revision_id=None` (the live-mode marker: the child's active revision, test
  traffic) and the same TTL and run as the router's grant.
- **Passing:** the token goes in a third variable per kind, next to the target's token and key:
  `EVAL_REASONING_AGENT_TEST_GRANT`, `EVAL_CHATBOT_AGENT_TEST_GRANT`, `EVAL_QA_AGENT_TEST_GRANT`.
- **Router side:** `_child_env` sets `EVAL_TEST_GRANT` to the child's grant when one is given, and otherwise removes
  the inherited `EVAL_TEST_GRANT`. A terminal run sets none of these variables, so it is unchanged.
- *Alternative:* make one grant valid for the router and its targets. That weakens D4 of the previous change (a
  grant is bound to one agent), and a child could then claim the router's staged revision.

**D6 - API.**
- `GET /api/agents/{id}/test-runs?status&limit&offset` returns runs with their summary, and sets `X-Total-Count`
  like the other paginated lists.
- `GET /api/agents/{id}/test-runs/{run_id}` returns the run plus `turns[]`. Each turn has `agent_id`,
  `agent_name`, `role` (`own` or `handoff`), `turn_id`, `external_id`, status, output, `governance_detail`,
  `trace_id`, `usage` and `decisions`.
- A run of another agent returns 404.
- `POST` adds `run_id` to its response and keeps `turn_ids` (the agent's own turns), so existing callers and tests
  are unaffected.

**D7 - UI.**
- **Runs tab:** `EXTERNAL_TABS` gains `runs` after `console`. `AgentPage` renders the new `ExternalRunLedger`, keyed
  on `?run=`, the same URL contract as the hosted tab.
- **List columns:** started, status, revision (`live · 1` / `staged · 2`), actor, turns, calls and tokens, and
  decision badges.
- **Detail:**
  - the input;
  - the prompt and skills, when given;
  - the process outcome and stderr;
  - one card per turn (hand-off turns labelled with the child agent and linked to its turn page).
- **Shared turn card:** the Test console's `TestTurn` (answer, `OutputFindings`, decisions table, `TraceView`) is
  extracted as `TestTurnCard`, so the console and the ledger render turns identically. The console's result banner
  links to `?tab=runs&run=<id>`.

**D8 - Already-made UI changes are recorded, not redone.**
These were made ahead of this change and are tested; this change only records them as requirements:
- Playground enabled under Settings;
- the Test console's system prompt and skills;
- the hosted instructions override.

**D9 - A live-revision run without overrides is live traffic (added after the first live check).**
- **Why:** a hosted agent's Live console turn is a real, evaluated live turn, and operators expect the same from an
  external agent: such a run is exactly what the agent does in production.
- **Rule:** a Test console run is live traffic when it targets the live revision with no system prompt and no
  skills. It is test traffic when it targets the staged revision or carries an instructions override. This is the
  same rule the hosted console applies to its instructions override.
- **Mechanism:**
  - Grants gain `traffic` (`test` | `live`; migration 0033, defaulting to `test` for existing grants), and the run
    records its traffic.
  - A live grant still links its turns to the run, but resolves to `test=False`: the turn goes to the live feed and
    the evaluation queue as usual.
  - A live grant is refused for a staged revision.
  - A router's hand-off grants carry the run's traffic.

## Risks / Trade-offs

- **Inputs and system prompts are stored.** They are stored as typed, like any turn input. The Test console is an
  operator tool; documented in the README.
- **A child that spawns its own grandchildren** (a router targeting a router) gets no grant for them. That is
  acceptable: the flavors in use only hand off one level, and such turns stay live, as today.
- **Stderr can be long or noisy.** It is truncated to 8 KB, keeping the tail where the error is.
- **The startup sweep** uses the current spawn timeout. If an agent's timeout was raised during a run, the sweep can
  only be later, never earlier.
- **Migration:**
  - `0032` adds a table and two nullable columns, and backfills nothing: existing test turns stay unlinked.
  - Downgrade drops them.
  - Rolling back the code without downgrading is harmless, because the new columns are nullable.
