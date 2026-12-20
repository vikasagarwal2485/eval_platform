# human-handoff Specification

## Purpose

Records the escalation of a conversation from an agent to a person - where it went, why, which personal data was
released and on what basis, and what happened afterwards - so the decision record does not stop at the human
boundary, for hosted and external agents alike.

## Requirements

### Requirement: Human hand-off destinations are a versioned, audited platform resource
The org baseline SHALL declare human hand-off destinations. Each destination SHALL have:
- an id;
- a channel: `ticket`, `email`, `phone` or `chat`;
- the highest data classification it may receive;
- the personal-data types it may receive unredacted (a subset of the platform's PII types, empty by default);
- a delivery method: a registered connector tool, or `agent` (the external agent delivers it itself);
- an optional description;
- an optional customer reply, sent to the customer when a hand-off is delivered.

Saving destinations SHALL create a new org-baseline version and an audit event, like any other baseline change.

Validation SHALL reject:
- a duplicate destination id;
- an unknown channel, classification or PII type;
- a delivery connector or tool that is not registered;
- a destination whose classification ceiling is lower than `public`.

#### Scenario: A destination is added
- **WHEN** an administrator saves a baseline with destination `billing-support` (channel `ticket`, ceiling
  `confidential`, unredacted `[person, email]`, delivered by `helpdesk.create_ticket`)
- **THEN** a new baseline version is stored, an audit event records the change and its actor, and the
  destination is listed on the Org baseline page

#### Scenario: An unregistered delivery tool is rejected
- **WHEN** a destination names delivery tool `crm.open_case` and connector `crm` is not registered
- **THEN** the save fails with a validation error at that destination's `delivery` path, and no version is created

### Requirement: Each destination has its own outcome-reporting token
The platform SHALL issue each destination a token used only to report outcome events for hand-offs to that
destination. The token SHALL:
- be shown once, when issued or rotated;
- be stored only as a hash;
- be rotatable, with an audit event for each rotation.

A destination's token SHALL NOT authenticate any other API, and SHALL NOT report events for another
destination's hand-offs.

#### Scenario: A token reports for its own destination only
- **WHEN** the token of `billing-support` posts an event for a hand-off to `fraud-desk`
- **THEN** the request is refused with 403 and no event is recorded

#### Scenario: Rotating a token
- **WHEN** an administrator rotates the token of `billing-support`
- **THEN** the old token stops working immediately, the new token is shown once, and an audit event records the
  rotation and its actor

### Requirement: Every escalation is a control-plane decision
Every escalation of a hosted or external agent's turn to a destination SHALL be decided by the control plane
before anything is delivered. The decision SHALL be one of:
- `allow`: the requested release is fully permitted;
- `redact`: the hand-off goes ahead, but with only the permitted personal-data types unredacted;
- `deny`: no hand-off.

The decision SHALL deny when any of these is true:
- the destination is unknown;
- the agent's `escalation` block does not list the destination;
- the turn's data classification is above the destination's ceiling.

The personal-data types released unredacted SHALL be the intersection of:
- the types found in the conversation that the hand-off would carry;
- the types the destination accepts;
- the types the agent's `escalation` block allows.

Every other type found SHALL be withheld, which means redacted in the delivered payload. An org policy SHALL be
able to withhold more types; it SHALL NOT be able to release more.

The decision SHALL follow the agent's enforcement mode:
- in `monitor` mode the hand-off proceeds as requested, and the record keeps what would have been decided;
- in `enforce` mode, if the control plane cannot decide, the hand-off is refused (fail closed).

#### Scenario: Card number withheld, name and email released
- **WHEN** a hosted help-center agent, handed a confidential request by the support router, escalates it - with a
  name, an email and a card number - to `billing-support`, which accepts `[person, email]`, and the agent's
  `escalation` block allows `[person, email, card]`
- **THEN** the decision is `redact`, the released types are `[email, person]`, the withheld types are `[card]`,
  and the delivered payload shows `[REDACTED_CARD]` in place of the card number

#### Scenario: Classification above the ceiling is denied
- **WHEN** a turn classified `restricted` is escalated to a destination whose ceiling is `confidential`
- **THEN** the decision is `deny` with code `classification_above_destination`, and nothing is delivered

#### Scenario: Monitor mode records what would have been withheld
- **WHEN** an external agent in `monitor` mode escalates with a card number to `billing-support`
- **THEN** the hand-off proceeds as requested, the decision is `allow`, its would-decision is `redact`, and the
  withheld types it would have applied are `[card]`

### Requirement: The hand-off record never holds conversation content
A hand-off record SHALL hold:
- the hand-off id, agent, runtime, turn, session and trace id;
- the destination and channel;
- the reason given for escalating;
- the classification and its reasons;
- the decision, released types, withheld types and the basis for each;
- the enforcement mode and the agent's revision;
- the delivery status and the external reference.

It SHALL NOT hold the conversation text, the delivered payload or any personal-data value. Unredacted values SHALL
exist only:
- in memory, while a hosted runtime builds the payload;
- in the payload delivered to the destination.

They SHALL NOT appear in the decision ledger, the run ledger, the turn, spans or outcome events.

#### Scenario: A released type the model only saw redacted reaches the destination
- **WHEN** a `pre_model` policy redacted the customer's email, the model's summary says `[REDACTED_EMAIL]`, and the
  destination may receive `email`
- **THEN** the delivered summary and reason carry the email from the customer's message (restored only when that
  message holds exactly one email), a withheld type's placeholder stays, and the stored summary stays redacted

#### Scenario: The record shows types, not values
- **WHEN** an operator opens the hand-off record of an escalated turn whose payload released an email address
- **THEN** it shows the released type `email` and its count, but not the address, and the turn's stored input
  remains redacted

### Requirement: A hosted agent's hand-off is delivered by the platform
For a hosted agent, once the decision allows the hand-off, the platform SHALL:
1. build the payload: the conversation so far, with withheld types redacted; the agent's summary and reason; the
   hand-off id; the session id; the trace id;
2. deliver it through the destination's connector tool;
3. store the reference that the tool returns (ticket id, case id or thread id) on the hand-off.

A delivery failure SHALL:
- mark the hand-off `delivery_failed`, with the error;
- end the turn with the agent's configured fallback reply;
- never retry silently to another destination.

#### Scenario: A ticket reference comes back
- **WHEN** a hosted agent's hand-off to `billing-support` is delivered and `helpdesk.create_ticket` returns
  `HD-10423`
- **THEN** the hand-off shows delivery `delivered` with external reference `HD-10423`, the ticket body contains the
  hand-off id, session id and trace id, and the turn's reply tells the customer a person will follow up

#### Scenario: Delivery fails
- **WHEN** the destination's connector is unreachable
- **THEN** the hand-off is `delivery_failed` with the connector error, the turn ends with the fallback reply, and
  no other destination is tried

### Requirement: An external agent's hand-off is decided by the platform and delivered by the agent
An external agent SHALL request a hand-off decision with:
- its ingest token;
- the destination, the reason and the turn and session ids;
- the conversation text to be handed over (scanned for personal data, then discarded).

The response SHALL return:
- the hand-off id and the decision;
- the released and withheld types;
- the handover text, with withheld types redacted.

The agent SHALL deliver the payload itself, and MAY report the external reference afterwards. The record SHALL mark
these hand-offs `delivered_by: agent`. Because the platform cannot verify that delivery, their delivery status
SHALL be `reported` rather than `delivered`.

#### Scenario: An external agent escalates
- **WHEN** an external agent requests a hand-off to `billing-support` for text containing an email and a card
  number
- **THEN** the response carries decision `redact`, released `[email]`, withheld `[card]`, and the text with
  `[REDACTED_CARD]`, and the ledger records the decision without the text

#### Scenario: An external agent reports the ticket reference
- **WHEN** the agent reports reference `HD-10424` for its hand-off id
- **THEN** the hand-off shows delivery `reported` with external reference `HD-10424`

#### Scenario: A denied hand-off returns no text
- **WHEN** the decision is `deny`
- **THEN** the response carries the code and reason and no handover text

### Requirement: Outcome events are appended to the hand-off's session
A destination SHALL report outcome events for its hand-offs, using its token and the hand-off id. The event types
SHALL be:
- `delivered`, `picked_up`, `info_requested`, `reassigned`, `resolved` and `closed`, each with an optional external
  reference and timestamp;
- `shared_onward`, with a recipient category (`internal_team`, `processor`, `third_party`, `authority`) and the
  personal-data types shared;
- `replied`, with the person's message for the customer (see "A person's reply joins the customer's
  conversation").

Events SHALL:
- be append-only;
- carry no conversation content (a `replied` event keeps only the turn its message became);
- be rejected if they carry an unknown type, an unknown hand-off or a free-text field longer than 500 characters;
- be shown in time order on the hand-off.

#### Scenario: A ticket's life is visible on the turn
- **WHEN** `billing-support` reports `picked_up` and then `resolved` for hand-off `h-1`
- **THEN** the turn page shows the hand-off with both events, in time order, and the time from hand-off to
  pick-up

#### Scenario: Onward sharing is recorded
- **WHEN** the destination reports `shared_onward` to `processor` with types `[email]`
- **THEN** the hand-off record lists that onward disclosure, and the agent's hand-off report counts it

#### Scenario: Events cannot be changed
- **WHEN** any client tries to edit or delete a recorded event
- **THEN** no API allows it

### Requirement: A person's reply joins the conversation of the agent that raised the hand-off
A destination SHALL be able to answer a hand-off with a `replied` event carrying a message of at most 4,000
characters. The platform SHALL:
- refuse a reply to a denied hand-off with 409;
- for a hosted hand-off, require the `run_id` the hand-off payload carried (the run that raised it): refuse a reply
  without it with 422, and refuse any event naming another run with 409 `run_mismatch`;
- append the message to the session of the agent that raised the hand-off (the hand-off's own agent and session), as
  a new turn written by a person after the escalated turn, linked to the hand-off - never to a router that routed
  the request there;
- store that turn's copy with that agent's `output` policies applied;
- record a `handoff_reply` control decision naming the destination, the reply turn and the types redacted from the
  stored copy;
- keep on the `replied` event only the reply turn's id.

A reply turn SHALL NOT be evaluated as an agent answer and SHALL NOT count in the agent's answer roll-ups or turn
counts. The customer's next turn SHALL have the reply in its history: in that session, or - for a routed turn - in
the router's session, which SHALL read replies to hand-offs raised below its runs without holding a copy.

A hosted hand-off's payload SHALL carry the run id that raised it, and the reference helpdesk SHALL store it on the
ticket and send it back with every event.

An external agent SHALL be able to read a hand-off's delivery status, events and replies with its ingest token, for
its own hand-offs only, so it can relay a reply through its own channel.

#### Scenario: A billing agent's reply reaches the agent that escalated
- **WHEN** `billing-support` replies "We've refunded the duplicate $49; it will show in 3-5 days." with run id
  `8138ccbf...` to a hand-off raised by `help-center-qa-hosted` in run `8138ccbf...` on a turn routed by
  `support-router-demo`
- **THEN** a turn written by `billing-support` appears in `help-center-qa-hosted`'s session after the escalated turn,
  none appears in `support-router-demo`'s, a `handoff_reply` decision is recorded, the hand-off shows the `replied`
  event, and no evaluation is queued for the reply turn

#### Scenario: A reply for another run is refused
- **WHEN** the destination replies to that hand-off without a run id, or with the router's run id
- **THEN** the reply is refused (422 without it, 409 `run_mismatch` with another) and no turn is added

#### Scenario: The customer's next message sees the reply
- **WHEN** the customer writes "Thanks - when exactly?" in the router's session after the reply
- **THEN** the router routes it to `help-center-qa-hosted`, whose turn runs with the person's reply in its history

#### Scenario: A reply to a refused hand-off is rejected
- **WHEN** a destination posts `replied` for a hand-off whose decision was `deny`
- **THEN** the request is refused with 409 and no turn is added

#### Scenario: An external agent reads the reply
- **WHEN** an external agent calls `handoff_status` for its own hand-off after the destination replied
- **THEN** it receives the delivery status, the events and the reply message; for another agent's hand-off it gets
  404

### Requirement: A hand-off is part of the turn's trace
A hand-off SHALL add a `handoff.human` span to the turn's trace, with these attributes:
- the hand-off id, destination, channel and decision;
- the released and withheld types;
- the delivery status and the external reference.

The span SHALL hold no personal-data values. The payload SHALL carry the trace id, so the trace can be found from
the ticket.

#### Scenario: The span appears in the waterfall
- **WHEN** an operator opens the trace of an escalated hosted turn
- **THEN** a `handoff.human` span sits under the turn's root span, with the destination, decision and external
  reference as span attributes

### Requirement: Hand-offs are visible on the turn and the agent
The turn page SHALL show a "Human hand-off" section for an escalated turn, with:
- the destination and channel;
- the decision and its reason;
- the released and withheld types, with their basis;
- the delivery status and external reference;
- the outcome events.

The agent's decisions list SHALL be filterable to `handoff`. The agent's Quality tab SHALL report, for the selected
window:
- the hand-off rate;
- the median time to pick-up;
- the share of hand-offs resolved;
- the share with `info_requested`;
- the share replied to by a person, and the median time to the first reply.

A routed hand-off SHALL be stored once, against the agent and turn that raised it, and SHALL also be shown from the
customer's conversation:
- the router's turn page SHALL show the "Human hand-off" section, labelled with the agent that raised it and linking
  to that agent's turn;
- the router's run, in the run list and run detail, SHALL show it with the destination, external reference and latest
  state, and SHALL link to the turn each reply became;
- a router's run SHALL say which agent it routed to ("routed to"), never "hand-off", so routing between agents is not
  mistaken for a hand-off to a person;
- the turn list SHALL mark each turn that ended with a person, its own or a routed one.

The turn list and run list SHALL show each turn's number, and every timestamp the platform shows SHALL be read as UTC
and displayed in the viewer's local time.

#### Scenario: A routed hand-off is visible from the router's conversation
- **WHEN** `support-router-demo` routes a turn to `help-center-qa-hosted`, which escalates to billing-support, and
  billing-support replies
- **THEN** the router's turn list marks that turn "to a person", its turn page shows the hand-off "raised by
  help-center-qa-hosted" with a link to that agent's turn, and its run row shows the turn number, "help-center-qa-hosted"
  as where it routed, and the hand-off's ticket, state and a link to the reply turn
- **AND** the hand-off is counted and evaluated only on `help-center-qa-hosted`

The agent that raised a hand-off SHALL show, on its turn page, each reply as stored with a link to the turn it became
in its own conversation; a router that routed the request SHALL link to it, never hold a copy. The agent's
Quality tab SHALL list the hand-offs it raised - raised time, turn, destination, ticket, state, time waiting or time
to first reply, and links to the replies - with those still waiting for a person first, longest-waiting first.

#### Scenario: The agent that escalated shows whether a person replied
- **WHEN** `help-center-qa-hosted` raised HD-2, which billing-support replied to, and HD-3, which nobody has picked up
- **THEN** its Quality tab lists HD-3 first as "waiting for pick-up" with the time waiting, then HD-2 as replied with
  the time to the first reply and a link to the reply turn in its own conversation
- **AND** its turn page for HD-2 shows the reply text on the `replied` event

#### Scenario: Timestamps read the same on every page
- **WHEN** the API returns one timestamp with an offset and another without one
- **THEN** both are read as UTC and shown in the viewer's local time

#### Scenario: The Quality tab shows hand-off metrics
- **WHEN** an agent had 40 turns in the last 24 hours, 4 of them escalated, 3 picked up within a median of 6
  minutes and 1 with `info_requested`
- **THEN** the Quality tab shows a hand-off rate of 10%, a median pick-up of 6 minutes and info requested on 25%
