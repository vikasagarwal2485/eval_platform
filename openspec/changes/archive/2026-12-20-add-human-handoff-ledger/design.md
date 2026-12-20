# Design

## Context

What exists today, and what this design builds on:

- **Decision ledger.** `control_decision` rows record every `model`, `tool` and `route` decision of both runtimes.
  They never hold content (`backend/app/control/service.py::_record`). Hosted runs also keep their decisions on the
  `harness_run` row (`decisions` JSON).
- **Agent-to-agent hand-offs.** These exist only for hosted routers (`handoff_fn` in
  `backend/app/harness/runtime.py`). They create child runs and nested spans.
- **Hosted turns.**
  - Classification runs on the raw input. The `input` hook then redacts it, and only the redacted text
    (`recorded_input`) is stored (`runtime.py`, around lines 500-506).
  - The raw input stays in scope for the rest of the turn, as the local `input` that the `handoff_fn` closure sees.
  - History from earlier turns (`prior_exchanges`) is the stored, already redacted text.
- **External agents.**
  - They call `/api/control/v1/route` and `/connectors/{name}/tools/{tool}` with their ingest token.
  - The SDK (`agents/eval_agent_sdk`) wraps those calls as `route()` and `tool()`, and reports the turn through
    `/v1/events`.
- **Org baseline.** `backend/app/harness/org_policy.py::OrgBaseline` is versioned (`HarnessOrgPolicy` rows) and
  audited on every save.
- **PII detection.** `policies/builtin.py::find_pii` handles patterns and `policies/entities.py::find` handles
  person and address. Both return counts by type.
- **Hand-off evaluation precedent.** The routing check (classifier-improvement loop) already judges a router's
  decision separately from the answer. The hand-off judgement follows that pattern.

## Goals / Non-Goals

**Goals:**
- One decision path for hosted and external escalations, recorded in the existing ledger.
- Unredacted values never written anywhere the platform stores.
- A stable hand-off id joins the platform record, the trace and the ticket or call record.
- Adding a new contact-centre or ticketing system needs no platform code: either a connector tool for delivery, or
  the events endpoint for outcomes.

**Non-Goals:**
- Storing or transcribing what happens on the human side (call audio, email bodies).
- Releasing unredacted values from earlier turns of the session. Only the current turn's raw input exists in
  memory; earlier turns are already redacted when stored. See Risks.
- A person routing the conversation back to an agent. A person's reply joins the conversation (D10); the customer's
  next message is handled by the agents as usual.
- Pushing a reply to the customer's own channel: the platform has none.
- Choosing a destination automatically from availability or opening hours.

## Decisions

### D1. Destinations live in the org baseline, not in a new resource

Destinations are a new `human_handoff.destinations` list in `OrgBaseline`. They are versioned, validated and
audited with it.

- *Why:* release allowances are org policy, and they are reviewed by the same people who own `allowed_providers`.
  Validation of agent specs and the catalog already reads the baseline.
- *Alternative:* a separate `handoff_destination` resource with its own versions. Rejected: a second versioned,
  audited policy object, with its own UI, for what is a handful of entries.
- The token for each destination (D6) is not part of the baseline document. It lives in a small table keyed by
  destination id, so that rotating a token does not create a baseline version.

### D2. A hand-off is a `ControlDecision` of kind `handoff`, plus a `human_handoff` row

Two records, each doing one job:

- **The decision row.** It keeps the ledger uniform: one list, filters and the same "why" view. For a hand-off it
  uses:
  - `group` = destination id;
  - `provider` = channel;
  - `reasons` = classification reasons;
  - `policies` = the release basis, for example `{type: card, withheld_by: destination}`.
- **`human_handoff`.** It holds what changes after the decision:
  - id, decision_id, agent_id, runtime, turn and session external ids, trace_id;
  - destination, channel, reason;
  - released and withheld types with counts;
  - delivery status (`pending | delivered | delivery_failed | reported | denied`);
  - delivered_by (`platform | agent`), external_ref, created_at.
- **`human_handoff_event`.** It is append-only: handoff_id, type, recipient_category, types, external_ref, note
  (500 characters at most) and ts.

`ControlDecision.kind` is `String(10)`, and `handoff` fits. *Alternative:* store hand-offs only in
`human_handoff`. Rejected: the audit question would then need two lists, and the decisions filter, the monitor-mode
would-decision and the governance revision logic would all be duplicated.

### D3. One decision function, two callers

`backend/app/control/handoff.py::decide_handoff(session, agent, destination, text, classification, mode,
revision)` does the following:

1. Resolves the destination and the agent's `escalation` block. A staged revision is used when a valid test grant
   is presented, as for the other decisions.
2. Runs `find_pii` and `entities.find` on `text` for every PII type, to get the found types and their counts.
3. Works out the released types:
   `released = found ∩ destination.unredacted ∩ escalation.release`, minus any type withheld by an org policy.
   Every other found type is withheld.
4. Denies when the destination is unknown or not listed, or when the classification is above the destination's
   ceiling.
5. Applies the enforcement mode. Monitor mode releases what was requested and records the would-decision.
6. Writes the `ControlDecision` and the `human_handoff` row.
7. Returns the decision and the handover text, with the withheld types redacted using the existing redaction
   tokens (`[REDACTED_CARD]`).

The text is never stored. Callers:

- **Hosted:** the runtime calls it from a new `escalate_fn` closure, next to `handoff_fn`. The closure passes the
  raw current-turn input followed by the redacted history (the history is already redacted, see Non-Goals).
  Classification comes from the turn's `request_class`.
  - For a router's target, "current-turn input" and "history" are the **customer's**: the router passes its raw
    input and its session's history to the target with the hand-off, in memory, over the runtime's internal
    `handoff_fn` call. The target's model still sees only the redacted input, and the target's stored input stays
    redacted. Without this the target, which runs in a fresh session on the router's redacted text, could release
    nothing and would hand over no conversation.
- **External:** `POST /api/control/v1/handoff` calls it with the text the agent sends, authenticated with the
  agent's ingest token. Classification is the strictest recorded for the turn's decisions, or the agent's declared
  level when there are none. This is the same rule live evaluation uses.

*Alternative:* let external agents declare which types they release, with no text sent. Rejected: the platform
would be recording the agent's claim rather than a decision. Sending the text costs one more trip of data the
agent already holds, and the platform discards it after scanning.

### D4. Hosted delivery reuses connectors

A destination's `delivery` names `connector.tool`. The runtime calls the tool through the existing connector path,
with these arguments:
`{handoff_id, session_id, trace_id, destination, channel, reason, summary, conversation}`.
The tool's result maps to `external_ref`: the first of `id`, `ticket_id`, `case_id`, `ref`, or the result text
trimmed to 200 characters. The connector call's `pre_tool` and `post_tool` policies still run, but they are
configured so they do not re-redact the released types:

- `pre_tool` PII policies skip the handover payload's `conversation` argument when the call is a hand-off delivery.
  The hand-off decision is the authority for that field.
- `post_tool` policies run as normal.

That exemption applies only to calls the runtime makes for a hand-off. The model cannot reach it by calling the
connector directly, because the hand-off delivery tool is not offered to the model as a connector tool.

A new reference connector `harness/connectors/helpdesk` (an MCP server like `kb_search`) provides `create_ticket`.
It writes tickets to a local SQLite file and returns `HD-<n>`. It is used by demos, tests and the docs.

*Alternative:* a dedicated HTTP webhook delivery type. Deferred: connectors already give us credential handling
(`${ENV}` references), allowlists and audit.

### D5. Who escalates, and how

**Routers coordinate; the agent that answers escalates.** A router always hands a request to one of its targets.
The target - a QA, chatbot or reasoning agent - knows whether it can answer, so it decides whether a person is
needed. Consequently:

- validation rejects an `escalation` block on a spec whose driver is `router` (`escalation_on_router`), and on an
  ExternalAgentSpec of an agent of kind `router`;
- the task catalog has no `escalate` action;
- the router's routing call is never offered `handoff_to_human`.

The single trigger is the **built-in tool `handoff_to_human(destination, reason, summary)`**, offered to the model
of single-shot agents and pipeline `llm` steps when `escalation.tool` is true and the turn has a tool-call budget.
The tool's `destination` is an enum of the spec's destinations.

*Alternative considered and dropped:* a catalog `escalate` action and a router-level tool (the first version of
this change). They made the router answer for a decision only the target can make, and gave two places to look for
why a conversation went to a person.

After a hand-off the turn ends:

- if delivery succeeded: with a fixed reply, either the destination's `customer_reply` or the default "I've passed
  this to our {channel} team; someone will follow up.";
- if the hand-off was denied or failed: with `escalation.fallback_reply`.

A model calling `handoff_to_human` counts against `max_tool_calls`. A routed turn's reply comes back through the
router unchanged, like any target answer.

### D6. Destination tokens and the events endpoint

`POST /api/control/v1/handoffs/{id}/events` takes `Authorization: Bearer <destination token>`. The token is:

- 32 random bytes, URL-safe, shown once;
- stored as `sha256`, like ingest tokens;
- issued by `POST /api/harness/org-policy/destinations/{id}/rotate-token`, which writes an audit event.

The endpoint checks that `human_handoff.destination == token's destination`. Agents use their ingest token to report
an external reference with `POST /api/control/v1/handoffs/{id}/reference`, accepted only for their own hand-offs.

*Alternative:* reuse the agent's ingest token for outcomes. Rejected: the contact centre is a different party and
should not be able to act as the agent.

### D7. Trace and SDK

- **Hosted.** The runtime's `TurnRecorder` adds a `handoff.human` span (kind `INTERNAL`) under the turn root span,
  with attributes `handoff.id`, `handoff.destination`, `handoff.channel`, `handoff.decision`,
  `handoff.released_types`, `handoff.withheld_types`, `handoff.delivery` and `handoff.external_ref`.
- **SDK.** `Turn.handoff(destination, reason, text, *, summary=None) -> dict` calls the endpoint and records the
  same span. `Turn.handoff_reference(handoff_id, ref)` reports the external reference, and
  `client.handoff_status(handoff_id)` reads its events and replies (D10). The reference router is a coordinator and
  does not escalate.

### D8. The hand-off judgement

The hand-off judgement is a second judge prompt, `handoff_v1`, in the live-evaluation worker.

- It runs after the answer evaluation, in the same paced queue and with the same evaluator set and filters.
- It sends a redacted view: the redacted conversation, the destination description, the decision, the reason and
  the summary.
- It stores the result as a `turn_evaluation` with `target = "handoff"`. Answer evaluations are `target = "answer"`,
  which is the default, so existing rows need no migration.
- The turn's answer score and the Quality roll-ups read only `target = "answer"`. Hand-off scores and outcome
  metrics get their own Quality section.

### D9. UI

All of the following reuses the detail-table, Fields and KeyValueTable components:

- **Org baseline** gains a "Human hand-off destinations" table, edited in the baseline YAML, with a rotate-token
  button for each row.
- **The agent Harness tab** shows the `escalation` block.
- **The turn drill-down** gains a "Human hand-off" section between Trace and Evaluation:
  - a Fields grid: destination, channel, decision, delivery, external reference;
  - a types table: type, count, released or withheld, basis;
  - an events table: time, type, detail.
  - External hand-offs are labelled "reported by the agent".
- **The decisions list** gains a kind filter.
- **A reply turn** is labelled as written by a person (the destination's name), in the conversation and Live feed.
- **A routed hand-off is shown where the customer is.** The hand-off is stored once, against the target that raised
  it (counts and the `handoff_v1` evaluation stay there). The router's turn page, run list and run detail find it
  through the run chain (`parent_run_id`), show who raised it and link to that turn and to the reply turns. Routing
  between agents reads "routed to", never "hand-off". Turn and run lists show the turn number and a "to a person"
  badge. A turn is opened by link with `?tab=conversations&turn=<id>`.
- **Timestamps.** SQLite returns naive datetimes, so some API timestamps carry no offset. The UI reads a zoneless
  timestamp as UTC (`parseUtc`) and shows every timestamp in the viewer's local time.

### D10. The person's reply joins the conversation of the agent that escalated

Replies are asynchronous: the escalating turn ended with the customer reply ("someone will follow up"), and a
person may answer minutes or days later.

- The destination posts `replied` to `POST /api/control/v1/handoffs/{id}/events` with `message` (at most 4,000
  characters), using its token. A reply to a denied hand-off is refused with 409. Several replies are allowed.
- **Which run it answers.** A hosted hand-off's payload carries `run_id`, the run that raised it; the reference
  helpdesk stores it on the ticket and sends it back with every event. A `replied` event to a hosted hand-off must
  carry it (422 without), and any event naming another run is refused (409 `run_mismatch`), so a reply can only
  reach the run, agent and session that asked for it.
- **Where it goes.** The agent that raised the hand-off - the one whose rules decided a person was needed - in the
  hand-off's own session, after the escalated turn. A router that routed the request there is a coordinator and
  gets no copy (an earlier draft appended the reply to the router's session; that put a person's turn on an agent
  that never asked for one).
- **What is stored.** A new turn in that session, `author = person`, input empty, output the message, with the
  hand-off id. The stored copy has that agent's `output` policies applied (a hosted spec's, or an external
  governance spec's). The `replied` event row keeps only the reply turn's external id - no content.
- **The decision.** A `ControlDecision` of kind `handoff_reply`: group = destination, the reply turn, `decision`
  `allow` or `redact` (when the output policies redacted the stored copy, with the counts as policies).
- **What sees it.** That agent's conversation and Live feed (a turn event). The customer keeps talking to the
  router, so the router's history (`prior_exchanges`) also reads the replies to hand-offs raised below its runs in
  that session - through the run chain, without a copy - and passes them to the target with the conversation (D3).
- **Pipelines see it too.** A pipeline `llm` step's prompt may use `{history}`: the conversation so far (redacted, as
  stored, with a person's reply marked `[Reply from <destination>]`), one line per message, empty when there is
  none. For a routed target it is the customer's conversation the router passed on; otherwise the agent's own
  session. It is allowed in `llm` prompts only - never in tool-step arguments, so the conversation is never sent to
  a connector. Without it a QA pipeline answers a follow-up from its knowledge base and ignores what the person said.
- **Never judged.** A person's turn is not queued for live evaluation and is left out of the answer roll-ups and
  turn counts; the Quality tab reports the share of hand-offs replied to and the median time to the first reply.
- **External agents** read a hand-off's status, events and replies with `GET /api/control/v1/handoffs/{id}` (ingest
  token, own hand-offs only) - SDK `handoff_status(id)` - and relay a reply through their own channel.

## Risks / Trade-offs

- **Earlier turns' personal data cannot be released.** A customer who gave their email two turns ago reaches the
  person as `[REDACTED_EMAIL]`. → Accepted for now: holding raw history would undo today's "stored redacted"
  guarantee. The judge's context-sufficiency score and `info_requested` events will show how often this matters.
  A later change could hold an encrypted, time-limited copy if it does.
- **External agents can deliver more than was allowed.** The platform decides but does not deliver. → The record
  says `reported` and the UI says so. Hosted is the choice where delivery must be enforced, which matches the
  existing audit-only labelling of `output` hooks.
- **Destinations may report onward sharing late or not at all.** → `shared_onward` is shown as reported by the
  destination. The agent's report counts hand-offs with no events after 7 days as "no outcome reported".
- **Free-text `note` on events could carry personal data.** → The 500-character cap applies, the note is scanned
  with `find_pii` on arrival, and any match is redacted before it is stored.
- **A person's reply can contain personal data.** → It reaches the customer as written (the person meant it for
  them); the stored copy is redacted by the customer-facing agent's `output` policies, and the next turn's model
  sees it through the usual history and input policies.
- **A reply can arrive long after the session went quiet,** or after the conversation moved on. → It is appended
  in time order with its hand-off id, so the conversation shows which question it answers.
- **The target receives the customer's raw request in memory.** → It is used only for the hand-off payload (as for
  any hosted turn's raw input); the target's model, run record and stored turn see the redacted text.
- **Exempting the hand-off payload from `pre_tool` PII policies could become a bypass.** → The exemption applies
  only to runtime-initiated delivery calls, which the model cannot invoke. A test asserts that a model-issued call
  to the same connector tool is still redacted.

## Migration Plan

1. Alembic `0035_human_handoff.py` creates `human_handoff`, `human_handoff_event` and
   `handoff_destination_token`, and adds `turn_evaluation.target` with a server default of `answer`. The unique constraint
   `uq_turn_evaluation_attempt` becomes (`turn_id`, `target`, `attempt_no`), so a hand-off judgement does not
   collide with the answer evaluation of the same attempt. This uses SQLite batch mode.
2. The org baseline gains an optional `human_handoff` section, and the seed file gains an example
   `billing-support` destination delivered by `helpdesk.create_ticket`. Existing baselines without the section load
   unchanged, and their content hash is unchanged.
3. AgentSpec and ExternalAgentSpec gain an optional `escalation`. Specs without it hash and behave as before.
4. Catalog: unchanged by this change.
5. Alembic `0036_handoff_reply.py` adds `agent_turn.author` (`agent` | `person`, server default `agent`) and
   `human_handoff_event.turn_external_id` (the reply turn), and widens `control_decision.kind` to 16 characters
   for `handoff_reply`. Existing turns read `author = agent`.
6. Rollback: remove destinations from the baseline. `decide_handoff` then denies every hand-off, and agents reply
   with their fallback. The tables can stay.
