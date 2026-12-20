# Proposal

## Why

The decision record stops where a customer-facing agent hands a conversation to a person. Agent-to-agent hand-offs
are recorded (run ledger, nested traces, `route` decisions). An escalation to a support queue, a phone callback or an
email thread is not. That is the point where unredacted personal data is most often released, and where larger
customers' most common audit question goes unanswered: "which agent touched which personal data, and where did it
go?" Today the platform cannot answer it for the human side of a conversation, and it does not judge whether the
escalation was right.

## What Changes

- **Human hand-off destinations.** A new versioned, audited platform resource, declared in the org baseline. Each
  destination is a queue or channel (`ticket`, `email`, `phone`, `chat`) with:
  - the highest data classification it may receive;
  - the personal-data types it may receive unredacted;
  - how the hand-off is delivered (a registered connector tool, or by the external agent itself);
  - a destination-scoped token for reporting outcomes.
- **Escalation is a control-plane decision.** A new decision kind `handoff` in the decision ledger records:
  - the destination, the reason, and the classification at the moment of hand-off;
  - which personal-data types were released unredacted and on which basis (destination allowance, agent allowance,
    org policy);
  - which types were withheld.

  It never stores message content. Decisions are `allow`, `redact` (release reduced to what is permitted) or `deny`.
  They follow the agent's enforce or monitor mode, and an enforced agent fails closed.
- **The agent that answers decides whether to escalate; routers coordinate.**
  - A router always hands a request to one of its targets and never escalates to a person itself. A router spec (or
    an external agent of kind `router`) with an `escalation` block is rejected.
  - The target - for example `help-center-qa-hosted` - either answers or raises the conversation to a person.
  - A router passes its target the original request and the conversation over the platform's internal channel,
    never to a model, so the target's hand-off can release what the destination allows.
- **Hosted agents escalate through the harness.**
  - An `escalation` block in the AgentSpec names the destinations the agent may use and the types it may release.
  - The runtime offers a built-in `handoff_to_human` tool to the agent's model (single-shot and pipeline steps).
  - The runtime builds the hand-off payload and delivers it through the destination's connector.
- **External agents escalate through the control plane.**
  - A new endpoint `POST /api/control/v1/handoff` returns the release decision.
  - A new SDK method `turn.handoff(...)` calls it.
  - The ExternalAgentSpec gains the same `escalation` block.
  - The agent delivers the payload itself. The ledger records what the platform allowed, marked as reported by the
    agent rather than delivered by the platform.
- **One reference across the boundary.** Every hand-off gets a hand-off id. The delivered payload carries it,
  together with the session id and trace id. The ticket or call reference that comes back is stored with the
  hand-off and shown on the turn. A `handoff.human` span joins the turn's trace.
- **Outcome events come back to the same session.** A new endpoint
  `POST /api/control/v1/handoffs/{id}/events`, authenticated with the destination's token, accepts an append-only
  timeline: `delivered`, `picked_up`, `info_requested`, `reassigned`, `resolved`, `closed`, `shared_onward`. Events
  carry no conversation content. `shared_onward` names a recipient category and data types, so onward disclosure is
  recorded too.
- **The person's reply comes back to the customer's conversation.** A `replied` event carries the person's message.
  The platform appends it to the customer-facing conversation (the router's session for a routed turn) as a new
  turn written by a person, records a `handoff_reply` control decision, and stores the copy under that agent's
  `output` policies. The reply is asynchronous: the escalating turn has already ended with "a person will follow
  up". External agents read replies with `GET /api/control/v1/handoffs/{id}` (SDK `handoff_status()`).
- **The hand-off is evaluated.** Live evaluation judges two things for every escalated turn, separately from the
  answer:
  - was escalating right;
  - was the context passed on sufficient.

  Outcome events (time to pick-up, `info_requested`, resolution) are shown next to the judge's scores. The agent's
  Quality tab reports hand-off rate, pick-up time and resolution.
- **UI.**
  - Destinations are shown on the Harness → Org baseline page.
  - The `escalation` block is shown on each agent's Harness tab.
  - A "Human hand-off" section on the turn page shows the decision, released and withheld types, the ticket
    reference and the event timeline.
  - The decisions list can be filtered to `handoff`.

## Capabilities

### New Capabilities
- `human-handoff`: destinations, the hand-off decision and its record, delivery and the cross-boundary reference,
  outcome events, and the turn/agent views.

### Modified Capabilities
- `agent-control-plane`: the decision ledger records two more kinds: `handoff`, with what was released and withheld,
  and `handoff_reply`, a person's reply joining the conversation.
- `agent-harness-spec`: the AgentSpec gains an optional `escalation` block, which a router spec may not declare.
- `external-agent-governance-specs`: the ExternalAgentSpec gains the same `escalation` block, except for routers.
- `live-evaluation`: escalated turns get a separate hand-off judgement (appropriateness, context sufficiency).

## Impact

- **Backend.**
  - New tables `handoff_destination_token`, `human_handoff` and `human_handoff_event` (migration 0035); a turn
    `author` column, the reply turn on events and a wider decision `kind` (migration 0036).
  - `ControlDecision.kind` gains `handoff` and `handoff_reply`.
  - New module `backend/app/control/handoff.py`.
  - New endpoints in `backend/app/api/control.py`.
  - Org baseline schema (`backend/app/harness/org_policy.py`).
  - `spec.py`: an `Escalation` model on AgentSpec and ExternalAgentSpec.
  - The runtime gains the built-in tool for single-shot and pipeline agents, and passes a router's original
    request and conversation to its target (`runtime.py`, `context.py`).
  - The live-evaluation judge gains a hand-off prompt.
- **SDK.** `agents/eval_agent_sdk` gains `Turn.handoff()`, `handoff_reference()`, `handoff_status()` and the span.
- **Connectors.** A reference `helpdesk` MCP connector (mock ticketing: `create_ticket`) for demos and tests.
- **Frontend.**
  - Org baseline: a destinations section.
  - Turn drill-down: a "Human hand-off" section.
  - Decisions filter: the `handoff` kind.
  - Quality tab: hand-off metrics.
- **Security.**
  - Destination tokens are stored hashed and rotated with an audit event.
  - Unredacted values exist only in memory while the payload is built and in the delivered payload, never in the
    ledger, the run record, the spans or the events.
- **Not in scope.**
  - Recording or transcribing calls or emails.
  - Two-way sync with specific CRM or contact-centre products (they integrate through the events endpoint).
  - Routing the conversation back from a person to an agent: the reply joins the conversation, and the customer's
    next message is handled by the agents as usual, with the reply in its history.
  - Pushing the reply to the customer's own channel (the platform has none); it is in the conversation, the Live
    feed and the API.
