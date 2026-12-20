# Tasks

## 1. Data model and baseline

- [x] 1.1 Alembic `0035_human_handoff.py` (D2, Migration Plan):
  - creates `human_handoff`, `human_handoff_event` and `handoff_destination_token`;
  - adds `turn_evaluation.target`, with a server default of `answer`;
  - changes `uq_turn_evaluation_attempt` to (`turn_id`, `target`, `attempt_no`) in SQLite batch mode.

  Add the ORM models in `backend/app/models.py`. Verify: `alembic upgrade head` and then `downgrade -1` on a copy of
  the dev DB; existing evaluations read `target = answer`.
- [x] 1.2 Add a `HumanHandoff` section with `Destination` models to `OrgBaseline` (`backend/app/harness/org_policy.py`):
  - destination fields: channel, ceiling, unredacted types, delivery, description, customer reply;
  - validation: duplicate ids, unknown types or classifications, unregistered `connector.tool`.

  Verify: unit tests for each rejection path; a baseline without the section loads unchanged with the same content
  hash.
- [x] 1.3 Seed an example `billing-support` destination in `harness/org-baseline.yaml`. Verify: a fresh DB seeds it,
  and the Org baseline compliance report still passes.
- [x] 1.4 Add the `Escalation` model (destinations, release, fallback_reply, tool) to `AgentSpec` and
  `ExternalAgentSpec` in `backend/app/harness/spec.py`, and validate destinations against the baseline in
  `validate.py`. Verify:
  - spec tests for valid, unknown-destination and empty-destinations cases;
  - an existing spec without `escalation` keeps its hash;
  - `schema_gen` output includes the block.
- [x] 1.5 Add the catalog `escalate` action for guards and an optional `escalate` on intents in the catalog
  schema, with destination validation. Verify: catalog tests for the two new scenarios; the shipped `tasks.yaml`
  still validates with an unchanged hash.
  *Superseded by 9.2: routers coordinate, so the catalog `escalate` action is removed.*

## 2. Hand-off decision

- [x] 2.1 `backend/app/control/handoff.py::decide_handoff` (D3). It:
  - resolves the destination and the escalation block (live or test-grant revision);
  - scans the text with `find_pii` and `entities.find`;
  - computes released and withheld types, with org-policy withholds;
  - checks the classification ceiling;
  - applies the enforce or monitor mode;
  - writes the `ControlDecision` (kind `handoff`) and the `human_handoff` row;
  - returns the redacted handover text.

  Verify: tests for each human-handoff "Every escalation is a control-plane decision" scenario, plus a test that no
  row or column holds the raw text.
- [x] 2.2 Fail closed in enforce mode when the decision cannot be made (DB or destination lookup error), and keep the
  would-decision in monitor mode. Verify: tests that mirror the existing fail-closed tests in
  `backend/tests/control`.
- [x] 2.3 Add the `handoff` kind filter to `GET /api/agents/{id}/control/decisions`, and add hand-off fields
  (destination, released, withheld, basis) to its output. Verify: an API test for the "operator answers the audit
  question" scenario.

## 3. Hosted runtime

- [x] 3.1 Add an `escalate_fn` closure in `backend/app/harness/runtime.py`. It:
  - passes the raw current-turn input and the redacted history to `decide_handoff`;
  - on allow or redact, delivers through the destination's connector tool with the hand-off payload;
  - maps the result to `external_ref`, or marks `delivery_failed`;
  - ends the turn with the customer reply or the fallback reply.

  Verify: runtime tests for delivered, delivery_failed (no retry elsewhere) and denied, each asserting the stored
  turn input stays redacted.
- [x] 3.2 Limit the `pre_tool` PII exemption to runtime-initiated delivery calls (D4, Risks). Verify: a test that a
  model-issued call to `helpdesk.create_ticket` is still redacted by `pre_tool`.
- [x] 3.3 Offer the built-in `handoff_to_human` tool (with a destination enum) to single-shot, pipeline `llm` steps and
  the router's routing call when `escalation.tool` is true, and count it against `max_tool_calls`. Verify: driver
  tests with a scripted gateway transport calling the tool.
  *Narrowed by 9.2: the routing call is no longer offered the tool.*
- [x] 3.4 Resolve the catalog `escalate` action in `drivers/catalog_router.py` as a hand-off, with no target agent
  call. Verify: a router test for the "complaint intent escalates to a person" scenario, and a deny when the router
  does not allow the destination.
  *Superseded by 9.2.*
- [x] 3.5 Add a `handoff.human` span to `TurnRecorder`, with the D7 attributes and no values. Verify: a recorder test
  on the exported span attributes.
- [x] 3.6 Store the hand-off on the run ledger: a `handoff` entry in `harness_run.decisions` and a hand-offs link to
  the `human_handoff` row. Verify: a run detail API test.

## 4. External agents and SDK

- [x] 4.1 Add `POST /api/control/v1/handoff` (ingest token, test grant header). It uses the strictest recorded turn
  classification and returns the decision, the types and the redacted text, or the code and reason with no text on
  deny. Verify: API tests for the three external scenarios.
- [x] 4.2 Add `POST /api/control/v1/handoffs/{id}/reference`. It is limited to the agent's own hand-offs and sets
  delivery to `reported`. Verify: tests for own versus another agent's hand-off.
- [x] 4.3 Add `Turn.handoff()` and `Turn.handoff_reference()` to `agents/eval_agent_sdk`, with the span. Verify: SDK
  tests against a stub platform.
- [x] 4.4 Add `--escalate-to` to `agents/classifier_router_agent.py`, so a `support` intent escalates instead of
  handing off. Verify: run it against the local platform and see the hand-off on the turn page.
  *Superseded by 9.2: the reference router is a coordinator; `--escalate-to` is removed.*

## 5. Outcome events and tokens

- [x] 5.1 Destination tokens: `POST /api/harness/org-policy/destinations/{id}/rotate-token` (shown once, sha256
  stored, audit event). Verify: tests for rotate, old token refused, audit row.
- [x] 5.2 Add `POST /api/control/v1/handoffs/{id}/events`. It checks the destination match, the event types, the
  recipient categories and the 500-character note cap; scans the note for PII and redacts it; and only appends.
  Verify: tests for wrong destination (403), unknown type (422), note redaction and the absence of edit or delete
  routes.
- [x] 5.3 Add a reference `harness/connectors/helpdesk` MCP server (`create_ticket` → `HD-<n>`, SQLite-backed) and a
  small `scripts/helpdesk_events.py` that posts `picked_up` and `resolved` for a hand-off. Verify: a connector test,
  and an end-to-end run with the hosted router demo agent.

## 6. Evaluation

- [x] 6.1 Add the `handoff_v1` judge prompt and worker path. It is queued after the answer evaluation, uses the same
  evaluator filters (self-judging, classification, gateway), sends redacted inputs only, and stores rows with
  `target = handoff`. Context sufficiency is N/A when the hand-off was denied. Verify: live-evaluation tests for
  the three scenarios, including that the answer score is unchanged.
- [x] 6.2 Limit answer roll-ups and turn badges to `target = answer`, and add hand-off metrics: rate, median
  pick-up, resolved share, info-requested share and "no outcome reported" after 7 days. Verify: a Quality API test
  with the 40-turn fixture from the spec.

## 7. Frontend

- [x] 7.1 Add a "Human hand-off destinations" table and a rotate-token action (show once) to the Org baseline page.
  Verify: vitest tests for render and rotate.
- [x] 7.2 Show the `escalation` block on the agent Harness tab, and label external delivery "reported by the agent".
  Verify: vitest test.
- [x] 7.3 Add a "Human hand-off" section to the turn drill-down (Fields grid, types table, events table). Its
  evaluation block shows the hand-off judgement next to the outcome events. Verify: an
  `AgentTurnDrilldown.test.tsx` case for hosted delivered, external reported and denied.
- [x] 7.4 Add the `handoff` kind to the decisions list filter and a hand-offs section to the Quality tab. Verify:
  vitest tests; `npm run typecheck`, `npm run lint` and `npm test` pass.

## 8. Specs, docs and end-to-end

- [x] 8.1 Update the README with hand-off destinations, the outcome events API and an SDK example. Verify:
  `openspec validate add-human-handoff-ledger --strict` passes.
- [x] 8.2 End to end with the local stack:
  - the hosted `support-router-demo` gains `escalation` to `billing-support`;
  - a duplicate-charge complaint with a name, email and card is escalated;
  - the ticket `HD-1` carries the hand-off, session and trace ids, with the card redacted;
  - `helpdesk_events.py` posts `picked_up` and `resolved`;
  - the turn page shows the decision, types, events, the `handoff.human` span and the hand-off judgement.

  Verify: screenshots or a short recording, and `pytest backend/tests` passes.

## 9. Routers coordinate, targets escalate, replies come back

- [x] 9.1 Alembic `0036_handoff_reply.py` (design Migration Plan 5): `agent_turn.author` (server default `agent`),
  `human_handoff_event.turn_external_id`, and `control_decision.kind` widened to 16 characters. Verify: upgrade and
  downgrade on a copy of the dev DB; existing turns read `author = agent`.
- [x] 9.2 Coordinator-only routers (D5):
  - reject `escalation` on a `router`-driver spec and on an external agent of kind `router` (`escalation_on_router`);
  - remove the catalog `escalate` action (guards and intents), the router's `handoff_to_human` offer and the
    reference router's `--escalate-to`.

  Verify: spec and governance-spec validation tests; catalog tests that `escalate` is rejected as unknown; router
  runtime tests that no hand-off tool is offered; the reference-router tests.
- [x] 9.3 Pass a router's raw input and session history to its target with the hand-off (D3), used only for the
  target's hand-off payload. Verify: a runtime test for the "routed target releases what the customer wrote"
  scenario, asserting the target's stored input and model messages stay redacted.
- [x] 9.4 The `replied` event (D10): message cap, 409 on a denied hand-off, the customer-facing session from the run
  chain (or the external hand-off's own), a person-authored turn with the agent's `output` policies applied, a
  `handoff_reply` decision, the event's reply turn id, no evaluation, a turn event for the Live feed. Verify: API
  tests for the four reply scenarios, and that the next turn's history contains the reply.
- [x] 9.5 `GET /api/control/v1/handoffs/{id}` (ingest token, own hand-offs) and SDK `client.handoff_status()`.
  Verify: API test (own vs another agent's) and an SDK test against a stub platform.
- [x] 9.6 Leave person turns out of answer roll-ups and turn counts; add the replied share and median time to first
  reply to the Quality summary; label person turns in the conversation and Live feed; add `handoff_reply` to the
  decision kinds. Verify: Quality API test, vitest tests, `npm run typecheck`, `npm run lint`, `npm test`.
- [x] 9.7 README: coordinator routers, target escalation, the `replied` event and `handoff_status`. Verify:
  `openspec validate add-human-handoff-ledger --strict` and the docs tests pass.
- [x] 9.8 End to end with the local stack: move `escalation` from `support-router-demo` to `help-center-qa-hosted`
  (new revisions); a duplicate-charge complaint is routed to the QA agent, which escalates with the name and email
  released; `helpdesk_events.py` posts `picked_up` and a `replied` message; the reply appears in the router's
  conversation and the next message sees it. Verify: screenshots and `pytest backend/tests` passes.
- [x] 9.9 `{history}` for pipeline `llm` prompts (design.md D10, "Pipelines see it too"): the templating variable,
  rejected in tool arguments; the runtime loads the conversation for a spec that uses it (the router's for a routed
  target). Verify: templating and validation tests, a runtime test that a routed QA pipeline's prompt contains the
  person's reply, and a live follow-up on `handoff-e2e-2` answered from the reply.

## 10. Seeing a routed hand-off from the customer's conversation

- [x] 10.1 API: the run list gives each run's turn id, the agents it routed to and the hand-offs to a person raised by
  it or a run below it (`handoff_briefs`: who raised it, destination, reference, state, reply turn ids); the run
  detail gives the same; the turn list and turn detail give each turn's hand-offs to a person, and the turn detail a
  router's `routed_handoffs` in full. Verify: a runtime/API test over a routed hand-off with a reply.
- [x] 10.2 UI: the router's turn page shows the routed hand-off ("raised by", links to that turn and the reply); the
  run list gets Turn and "Routed to · person" columns; routing reads "routed to/from" instead of "hand-off"; the turn
  list shows the turn number and a "to a person" badge; `?turn=<id>` opens a turn. Verify: vitest tests,
  typecheck, lint.
- [x] 10.3 Timestamps: a zoneless API timestamp is read as UTC in `fmtDate` and `fmtDuration`. Verify: a unit test
  with zoned and zoneless timestamps.
- [x] 10.4 Live check on `support-router-demo` and `help-center-qa-hosted` after a backend restart and a frontend
  build: session `handoff-e2e-2` shows the hand-off and reply from the router's Runs, Conversations and turn page.
- [x] 10.5 Review fixes:
  - the Runs table puts the Run id beside Turn and the "Routed to · person" column last, so its spare width falls at
    the end of the row;
  - a router's hand-off span is `handoff_to_<target agent name>` (hosted and reference router), not
    `handoff_to_<kind>_agent`;
  - the delivered summary and reason restore a released type's placeholder from the customer's message (one distinct
    value only); the stored summary stays redacted and the turn page says so.

  Verify: catalog-routing and reference-router span tests; runtime tests for the restore (released restored,
  withheld kept, two values kept); vitest tests.
- [x] 10.6 The raising agent sees the person's response: a `replied` event on its turn page carries the reply as
  stored and a link to the reply turn (`handoff_view`); `GET /api/agents/{id}/handoffs` lists its hand-offs, waiting
  for a person first, with time waiting, pick-up and first-reply times; the Quality tab shows that list. Verify: an
  API test (reply on the raising turn, list order and states) and vitest tests.
- [x] 10.7 Live check after a backend restart: `help-center-qa-hosted`'s Quality tab lists HD-3 waiting and HD-2
  replied; turn #303 shows Sam's reply.
- [x] 10.8 Reply goes to the agent that escalated, validated by run id (D10): the hosted payload carries `run_id`; the
  helpdesk ticket stores it and `helpdesk_events.py` sends it back; a hosted reply without it is refused (422) and
  any event naming another run is refused (409 `run_mismatch`); the reply turn is recorded in the raising agent's
  session, not the router's; the router's history reads routed replies through the run chain. Verify: API test of
  the run id checks, runtime tests (reply placement, payload run id, the routed follow-up still sees the reply),
  the events-script test.
- [x] 10.9 Live check after a backend restart: reply to HD-3 with `helpdesk_events.py --ticket HD-3 --reply ...`;
  the reply turn appears under `help-center-qa-hosted` (run `8138ccbf...`'s session), not `support-router-demo`;
  a reply naming another run is refused.

