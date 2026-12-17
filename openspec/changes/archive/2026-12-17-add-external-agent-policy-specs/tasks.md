# Tasks

## 1. Governance spec model and validation

- [x] 1.1 Add `ExternalGovernanceSpec` (kind `ExternalGovernanceSpec`) to `app/harness/spec.py`, reusing `Policy`, `POLICY_HOOKS` and a budgets model without `timeout_s`/`max_handoff_depth`. Verify: unit tests accept the D1 example and reject `declared_models`.
- [x] 1.2 Implement validation against the org baseline and agent: enforcement floor, registered and org-allowed connectors, fallback keys and models, budget caps, `post_model` refused with its reason, `person`/`address` detection availability, and `output` policies marked audit only. Verify: one test per rejection and one for the audit-only marking.
- [x] 1.3 Add a builder that turns an agent's four governance columns into an `ExternalGovernanceSpec` (no policies, no budgets). Verify: round-trip test from columns to spec to `control_governance.out` shape.

## 2. Revisions and lifecycle

- [x] 2.1 Generalise `app/harness/governance.py` create, stage, unstage, promote and rollback to external agents (runtime dispatch, the same hashing, "one active and one staged" rule and audit events). Verify: lifecycle tests for an external agent, including "unchanged spec creates no revision". *(Done as `app/control/governance_spec.py`, which reuses the revision table, hashing and audit actions; the revision API dispatches by runtime. The hosted lifecycle is bound to model slots, so sharing its functions would have meant branching inside every one.)*
- [x] 2.2 On promote and rollback, write the active revision's values to the agent's four governance columns in the same transaction. Verify: the columns change only on promote, rollback or migration.
- [x] 2.3 Implement staged fallback groups (`{slug}__{key}__policy__r{n}`) with key re-mint on stage, re-point and clean-up on promote, deletion on unstage, and the data-sharing acknowledgment check on activation. Verify: gateway-sync tests with a fake gateway.
- [x] 2.4 Add `governance_for(agent, grant)` with a per-(agent, revision) cache invalidated on stage, promote and rollback. Verify: a test that a promote is seen by the next resolve.

## 3. Control-plane enforcement

- [x] 3.1 Pass the resolved revision's policies to `PolicyEngine` in `app/control/service.py` (`input`, `pre_model`), and apply revision budgets within org caps via `effective_limits`. Verify: the "agent policy redacts what the org policy only classifies" and "agent budget tighter than the org cap" scenarios.
- [x] 3.2 Apply the revision's connector list and `pre_tool`/`post_tool` policies in `app/control/tools.py`, and add the `max_tool_calls` counter to `control_turn_usage` (Alembic). Verify: the "tool arguments redacted" and "outside the allowlist" scenarios.
- [x] 3.3 Apply the router's `input` policies in `app/control/routing.py` before classification. Verify: the "pattern guard refuses a route" scenario calls no model.
- [x] 3.4 Record the governance revision and the test-grant outcome on each `ControlDecision` (Alembic columns), and show them in the decisions API. Verify: the "decision names the revision and the grant" scenario.

## 4. Test grants and test traffic

- [x] 4.1 Add `control_test_grant` (hashed token, agent, revision, expiry, revoked) and its issue, validate and revoke functions, including the grant-less live-mode test marker. Verify: tests for valid, expired, revoked and foreign-agent grants.
- [x] 4.2 Accept `x-eval-test-grant` on `/control/v1/decide`, tool, route and ingest calls. An invalid grant falls back to the active revision and is recorded as rejected. Verify: the "agent cannot choose its staged spec" scenario.
- [x] 4.3 Add `traffic` and `governance_revision` to `agent_turn` (Alembic). Set them at ingest from the grant or marker, and set `traffic=test` on the route's harness run. Verify: the ingest test "a test turn is stored apart".
- [x] 4.4 Exclude test traffic from the evaluation worker queue, the improvement loop, quality, latency and error statistics, governance status and the live feed, and add `traffic=test` to the turns API. Verify: tests for each exclusion.

## 5. Gateway, SDK and redaction counts

- [x] 5.1 Build `redactions` (hook, policy id, source, type, count) on decision, tool and route answers from engine records. Verify: no matched text in any answer (test with a known email).
- [x] 5.2 In `gateway/control_guard.py`, forward `x-eval-test-grant` to the decision service and return `x-eval-policy-redactions`. Verify: guard unit tests with a fake decision service.
- [x] 5.3 In `agents/eval_agent_sdk`, send `EVAL_TEST_GRANT` as `x-eval-test-grant` on gateway, tool, route and ingest calls, pass it through hand-off env, and record `harness.policy.redactions` on chat, tool and route spans (add the constant to both telemetry modules). Verify: SDK tests and the constant-parity test.

## 6. Output audit at ingest

- [x] 6.1 Run `output` policies (org, then the turn's revision) on `turn.end` for external turns. Redact the stored output and set `output_redacted`; record a `deny` as an `output_policy_violation` flag and record findings in `governance_detail`. Never reject ingest. Verify: the "name redacted in the store" and "denied output flagged" scenarios.

## 7. APIs

- [x] 7.1 Open the `/harness/agents/{id}/revisions*` endpoints to external agents (create validates `ExternalGovernanceSpec`). Verify: API tests for create, stage, promote and rollback on an external agent.
- [x] 7.2 Reject the four governance fields in an external agent's settings PATCH with `409 governance_in_spec`, and make registration create revision 1 in the same transaction. Verify: the "settings no longer edit governance" and "registration creates revision 1" scenarios.
- [x] 7.3 Add `POST /agents/{id}/test-runs {input, revision}` that issues a grant or marker, spawns through `playground_spawn`, revokes on exit and returns the turn id. Verify: an API test with a fake spawn, and that a staged run without a staged revision is refused.

## 8. Migration

- [x] 8.1 Write the Alembic migration that creates an active revision 1 for every external agent from its columns (with audit events), and a downgrade that deletes them. Verify: an upgrade test asserting identical decisions before and after for a sample agent, and that downgrade leaves the columns intact.

## 9. Frontend

- [x] 9.1 Add the Governance spec tab for external agents (revision list, diff, editor with policy form, lifecycle actions; "audit only" badge on `output` policies; `post_model` not offered). Verify: component tests. *(The editor is YAML with a Check button, a guide to where each hook applies, and the policies table with audit-only badges. Hosted specs have no policy form to reuse, so none was added.)*
- [x] 9.2 Remove `GovernanceFields` from external Agent settings and link to the tab; keep governance fields at registration. Verify: the updated AgentSettingsPanel and AgentsPage tests.
- [x] 9.3 Enable the Test console for playground-eligible external agents, with a live/staged selector, the turn, its decisions (revision, grant) and its policy findings. Verify: component tests and the Maria scenario against a staged redaction policy.
- [x] 9.4 Show audit-only output findings and the "stored output redacted" marker on the turn page, and filter test traffic on the agent's turns lists. Verify: turn drilldown tests.

## 10. End-to-end verification and docs

- [ ] 10.1 End-to-end check on `support-agent`: stage a `request-pii` revision, run the Maria request in the Test console (`redact` under the staged revision, redactions on the chat span, test turn not evaluated), promote it, and confirm the live turn shows the same redactions. Record the result in the change.
  - 2026-12-17, staged half: revision 1 came from the migration (`created_by: migration`, the agent's settings, no policies). Revision 2 (`request-pii` on pre_model/pre_tool, `output-pii` audit only) validated and staged. The Test console run on the staged revision gave test turn 271: `traffic: test`, `governance_revision: 2`, no evaluation, and listed only under `traffic=test`. Its 3 model decisions were `redact` by `request-pii` (agent) with email and person counts; its 2 kb-search calls were allowed (the queries had no PII). Every decision was under revision 2 with a valid grant. The model saw `[REDACTED_PERSON]`/`[REDACTED_EMAIL]`. The chat spans carry `harness.policy.redactions` and `harness.governance.revision=2`. Found and fixed: a policy that redacts several messages listed one count per message (`person=1,person=1`); the counts are now summed (`person=2`). Pending: promote, then a live turn.
- [x] 10.2 Update README and `agents/README.md` (governance spec, hook table with audit-only `output`, test grants, the settings API change). Verify: the docs render and match the specs.

## 11. The gateway records what the model received (D11)

- [x] 11.1 Gateway span in `gateway/control_guard.py`:
  - parented by the request's `traceparent`;
  - carries the decision, redactions, revision and classification, plus `gen_ai.input.messages` as forwarded;
  - a refused call's span has no messages;
  - message capture can be switched off;
  - the span id is returned as `x-eval-gateway-span-id`, and the span is ended by the success or failure event.

  Pin the OTel SDK and exporter in `gateway/requirements.txt`. Verify: `test_control_guard.py` gateway span tests,
  including that the redacted text is recorded and never the original, and that the names match the SDK's.
- [x] 11.2 The SDK sends `traceparent` from the turn's root span on gateway calls, records
  `harness.gateway.span_id`, and links its chat span to the gateway span. The backend's telemetry mirror gains the
  constant. Verify: `test_sdk_control.py` (the trace context is sent and the link is made; nothing is sent without
  tracing) and `test_recorder.py`.
  - The reference reasoning agent calls the gateway through `litellm.completion`, not the SDK's `chat()`. It now sends
    `traceparent` with its control headers and passes the gateway's `x-eval-*` response headers (litellm keeps them
    as `llm_provider-x-eval-*`) to `llm_call(control=...)`. Before this, its gateway spans were orphan root traces
    and its chat spans had no decision attributes. Verify: `test_reference_agents.py`.
- [x] 11.3 Live check after restarting the gateway with `EVAL_OTEL_ENDPOINT`: a turn with personal data
  has a `llm-gateway` span in its trace whose `gen_ai.input.messages` holds the redacted text, linked from the
  agent's chat span.
  - 2026-12-17, discovery-agent (reasoning agent), staged revision 2, run `7dde5f2c`, turn 280: the trace holds 4
    `llm-gateway` spans under the turn's root span, each `redact` with `[REDACTED_PERSON]`/`[REDACTED_EMAIL]` in
    `gen_ai.input.messages` and never the original name or address. Each agent chat span carries the decision, the
    redaction counts and `harness.gateway.span_id`, and links to its gateway span. The answer is no longer empty.
    The first attempt (run `ffd85e5d`) showed the reasoning agent sent no `traceparent` (fixed, see 11.2), and its
    verify call returned no text after 3,511 reasoning tokens, so the turn's answer was empty (the agent now falls
    back to the solve step's working).

