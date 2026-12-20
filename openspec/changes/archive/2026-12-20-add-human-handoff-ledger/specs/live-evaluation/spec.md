# Spec Delta

## ADDED Requirements

### Requirement: An escalated turn's hand-off is judged separately from its answer
For every evaluated turn with a hand-off, the platform SHALL also ask the turn's evaluators to judge the hand-off.
The judges SHALL score two criteria from 1 to 5, each with a reason:
- **escalation appropriate**: given the conversation, should it have gone to a person, and to this destination;
- **context sufficient**: does the handover summary let a person act without asking the customer again.

The judges SHALL see only:
- the redacted conversation;
- the destination's description;
- the decision;
- the agent's reason and summary.

They SHALL never see unredacted values. The same rules as for answer evaluation SHALL apply:
- no self-judging;
- an evaluator the classification does not allow is skipped;
- calls go through the gateway.

The hand-off score SHALL be stored and shown apart from the answer score, and SHALL NOT change it. Outcome events
SHALL be shown next to the hand-off score but SHALL NOT change it:
- time to pick-up;
- `info_requested`;
- `resolved`.

#### Scenario: A good escalation with a thin summary
- **WHEN** a judge scores a hand-off where a duplicate-charge dispute went to `billing-support` with the summary
  "customer has a billing issue"
- **THEN** escalation appropriate scores high, context sufficient scores low with a reason naming the missing
  invoice details, and the answer score is unchanged

#### Scenario: A denied hand-off is still judged
- **WHEN** a hand-off was denied because the classification exceeded the destination's ceiling
- **THEN** the judges score whether escalating was appropriate, and context sufficiency is marked not applicable

#### Scenario: Re-asking is shown next to the score
- **WHEN** the destination reported `info_requested` for a hand-off whose context sufficiency scored 4
- **THEN** the turn page shows the score and the `info_requested` event side by side, and the agent's Quality tab
  counts the hand-off under info requested
