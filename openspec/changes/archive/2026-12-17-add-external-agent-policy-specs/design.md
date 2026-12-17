# Design

## Context

See proposal.md for why. The current state this design builds on:

- **The control plane's three external entry points** each build `PolicyEngine(org.policies, [])`, passing an empty
  agent list:
  - model calls: `app/control/service.py`, hooks `input` and `pre_model`, called by `gateway/control_guard.py` before
    each request;
  - connector tools: `app/control/tools.py`, hooks `pre_tool` and `post_tool`;
  - catalog routes: `app/control/routing.py`, hook `input`.
- **An external agent's governance** is four columns on `agent`: `data_classification`, `enforcement_mode`,
  `policy_fallbacks` and `connector_allowlist`. `app/control/governance.py` validates and audits them, and they are
  edited in Agent settings (the `GovernanceFields` component).
- **Hosted revisions** live in `agent_spec_revision`, with lifecycle code in `app/harness/governance.py`: create,
  stage (which re-syncs groups and re-mints the scoped key), activate/promote, rollback, and audit.
- **The Test console** (`TestConsole.tsx`, `POST /harness/agents/{id}/invoke`) runs hosted agents only.
  `mode=test` runs the staged revision and records only a harness run, never an `agent_turn`.
- **Playground spawns** (`app/core/playground_spawn.py`) start the agent's real script with credentials passed in
  environment variables. The script reports its turn through normal ingest.
- **The gateway** returns decisions in `x-eval-*` headers. The SDK records them on spans
  (`CONTROL_HEADER_ATTRIBUTES`).
- **Per-turn budgets** for external agents are kept in `control_turn_usage` and checked against the org caps only
  (`app/control/budgets.py`).

## Goals / Non-Goals

**Goals:**
- Hosted and external policies share one policy model (`app.harness.spec.Policy`) and one engine. External specs
  have no second policy language or evaluator.
- Every external decision is attributable to the revision it was made under.
- Only the platform can select a staged revision.
- Upgrading changes no live decision.

**Non-Goals:**
- `post_model` enforcement at the gateway.
- Evaluation gates on external promotions.
- Versioning declared models, hand-off agents or evaluators.
- Making `output` enforceable.
- Governing calls that bypass the gateway or connectors (reconciliation still only detects them).
- Changing hosted specs or the hosted runtime.

## Decisions

### D1. Reuse `agent_spec_revision` with a separate document kind
External governance revisions are stored in `agent_spec_revision` with `spec.kind = "ExternalGovernanceSpec"`
(`apiVersion: harness/v1`). The hosted kind is `AgentSpec`. A new pydantic model in `app/harness/spec.py` reuses
`Policy`, the hook names and the per-type hook support, plus a budgets model that excludes `timeout_s` and
`max_handoff_depth`:

```yaml
apiVersion: harness/v1
kind: ExternalGovernanceSpec
data_classification: internal
enforcement_mode: enforce
policy_fallbacks: {default: gemma4:e4b}
connectors: [kb-search]
budgets: {max_llm_calls: 6}
policies:
- {id: request-pii, type: pii, hooks: [pre_model, pre_tool], action: redact, config: {types: [email, person]}}
```

The lifecycle functions in `app/harness/governance.py` are generalised: create, stage, unstage, promote, rollback,
the "at most one active and one staged" rule, content hashing and audit. They branch only where hosted and external
differ: hosted staging syncs slot models; external staging syncs fallback groups, D5. `get_hosted_agent` becomes a
runtime check per operation.

*Alternative:* a new `external_governance_revision` table. Rejected because it duplicates the lifecycle, audit,
diff and UI code that the revision model already has. One table also keeps "every agent has revisions" uniform.

### D2. The active revision is the source of truth; agent columns become a cache
The control plane reads governance through one resolver, `governance_for(agent, grant)`. It returns the active
revision's document, or the staged one under a valid grant (D4). The four `agent` columns are rewritten on
promote and rollback, so existing readers keep working during the transition: the agents list, the eval worker's
classification lookup, `control_governance.out` and the gateway sync. Writes to them from settings are removed.

The resolver result is cached per (agent, revision id) for the process, invalidated on promote, rollback and
stage, because the gateway calls the decision service on every model call.

*Alternative:* drop the columns. Rejected for this change: too many readers change at once. A later change can
remove them.

### D3. One engine call per hook: org policies, then agent policies
Each entry point builds `PolicyEngine(org.policies, revision.policies)`. The engine already evaluates org entries
first, threads redactions and records each decision's `source`. Nothing new is needed for the precedence, which
gives "can add, cannot weaken" by construction.

The route endpoint applies `input` before the classifier runs. Budgets: `app/control/budgets.py` takes
`effective_limits(revision.budgets, org.budget_caps)`, the hosted helper. `max_tool_calls` is checked in
`tools.py` against the same `control_turn_usage` row, which gains a tool-call counter.

### D4. Test grants: platform-issued, short-lived, bound to agent and revision
Issuing a grant:
1. A Test console run against the staged revision creates a `control_test_grant` row with a random 32-byte token
   (stored hashed), the agent, the revision id, `expires_at` (now + the spawn timeout) and `revoked_at`.
2. The token is passed to the spawned script as `EVAL_TEST_GRANT`, in the environment like other spawn
   credentials.
3. The grant is revoked when the spawn returns.

Carrying it: the SDK sends the token as `x-eval-test-grant` on:
- gateway requests (`control_guard` forwards it to `/decide`, as it forwards the turn headers);
- tool and route calls;
- ingest batches.

The token is also inherited by hand-off children, through the hand-off env, so a router's staged test covers its
whole chain. Each child's own active revision still applies unless the grant covers that child too: a grant names
one agent.

Validation compares the hash, the agent (the calling key's agent) and the expiry. A failed check is recorded on the
decision as `test_grant: rejected` and falls back to the active revision. A grant is never an error, so a broken
grant cannot block live traffic.

A live-mode Test console run gets no grant. It uses the active revision and its turns are still marked test traffic,
via a grant-less test marker (D6).

*Alternatives:*
- A header like `x-eval-revision: staged` trusted from the agent. Rejected: the agent could pick a looser staged spec.
- A separate gateway key per test spawn. Rejected: it means minting and revoking LiteLLM keys per run, which is slower
  and tied to the gateway's admin key.

### D5. Fallback groups of a staged revision
Policy fallback groups are named `{slug}__{key}__policy` today. Staging a revision whose fallback for a key differs
creates a candidate group `{slug}__{key}__policy__r{n}` and re-mints the agent's playground gateway key to include
it. This reuses `resync_and_mint`'s pattern.

The decision service maps a substitution under a staged revision to the candidate group. Promotion re-points
`{slug}__{key}__policy` to the new model, deletes candidate groups and re-mints. Unstage deletes candidate groups.

### D6. Test traffic on `agent_turn`
`agent_turn` gains `traffic` (`live` default | `test`) and `governance_revision` (nullable). Ingest sets
`traffic=test` when a batch carries a valid grant, or a spawn-scoped test marker. The marker is a second random
token the Test console issues for live-mode runs, validated the same way but selecting no revision.

The traffic filter is added to:
- the evaluation worker's queue query;
- the improvement loop's collection (via the route run, which is created with `traffic=test`);
- quality, latency and error statistics;
- governance status;
- the live feed.

The turns API takes `traffic=test` to list them.

*Alternative:* do not store test turns as `agent_turn` (as hosted tests do) and keep them only in a harness run. This
was rejected. External turns arrive through ingest, the only path the script knows, and diverting them would mean
a second ingest contract.

### D7. Redactions travel as counts
The decision answer gains `redactions: [{hook, policy_id, source, type, count}]`, built from the engine's decision
records, which already carry `meta.types` and `meta.counts`. The gateway emits `x-eval-policy-redactions` as a
compact string, `pre_model:request-pii:agent:email=1,person=1;...`. The tool and route responses carry the same list
in their JSON. The SDK sets the hosted-compatible attribute `harness.policy.redactions`, with the same string form,
on chat, tool and route spans. No text is ever included.

### D8. Output audit at ingest
On `turn.end` for an external turn, `ingest_apply` resolves the turn's revision: the one recorded on the turn, else
the active one. It runs `PolicyEngine(org.policies, revision.policies).run("output", output)` with deny recorded,
not raised.
- `redact` replaces the stored `output` and sets `output_redacted = true`.
- `deny` sets a flag recorded in the turn's `governance_detail` (`output_policy_violation` with the policy id).

Findings go to `governance_detail.output_findings`: policy, source, action, types and counts. This runs in-process
with the existing regex and pattern detectors. `person`/`address` use the same local detector as hosted
classification, with the same failure rule. Ingest is never rejected. The evaluation worker, which runs later, sees
the stored (possibly redacted) output.

### D9. API and UI
**Endpoints:** generalise `/harness/agents/{id}/revisions*` to external agents. They already return documents and
diffs. External create validates `ExternalGovernanceSpec`; stage, unstage, promote and rollback dispatch by runtime.
The settings PATCH rejects the four governance fields for external agents with `409 governance_in_spec`.
Registration keeps them and creates revision 1 in the same transaction.

**Frontend:**
- **Governance spec tab** for external agents. It reuses the Harness tab's revision list, diff and lifecycle buttons
  with a governance-spec editor: YAML plus the policy form already used for hosted specs. `output` policies get an
  "audit only" badge with the explanation, and `post_model` is not offered.
- **Agent settings** drops `GovernanceFields` for external agents and links to the tab.
- **Test console** is enabled for playground-eligible external agents. It calls a new
  `POST /agents/{id}/test-runs {input, revision: live|staged}`, which issues the grant or marker, spawns through
  `playground_spawn` and returns the turn id. It shows the turn, its decisions (with revision and grant) and its
  findings.

### D10. Migration
An Alembic revision, for every `agent` with `runtime != 'hosted'`:
1. builds the `ExternalGovernanceSpec` from the four columns, with no policies and no budgets;
2. inserts it as revision 1, `active`, `created_by = 'migration'`;
3. writes one audit event per agent.

The same builder is used by registration. Downgrade deletes those revisions. The columns are untouched, so downgrade
loses nothing.

### D11. The gateway records the messages as forwarded

**The problem.** The agent cannot show what the model received: redaction happens at the gateway, after the SDK has
built its request.

**What the gateway records.** With `EVAL_OTEL_ENDPOINT` set, the control guard records a `chat <group>` span (service
`llm-gateway`) for each decided external call. Its parent comes from the `traceparent` the SDK now sends, which
points at the turn's root span: the SDK writes its own chat span only after the call returns, so that span cannot be
the parent. The span carries:
- the decision, its id and mode;
- the redaction counts, the revision and the classification;
- `gen_ai.input.messages` from the request as forwarded, truncated at 64,000 characters with a marker.

**Linking the two spans.** The gateway returns `x-eval-gateway-span-id`. The SDK records it as
`harness.gateway.span_id` and adds an OpenTelemetry link from its chat span to the gateway span.

**Edge cases:**
- A refused call ends its span at once, with no messages.
- An open span is keyed by a string in the request metadata, because LiteLLM serialises metadata into its logs.
- A span whose call never reports back is ended after 15 minutes.
- `EVAL_GATEWAY_CAPTURE_MESSAGES=false` keeps the span without the messages.
- Tracing errors are logged and never fail a call.

**Packages.** The gateway pins `opentelemetry-sdk` and the gRPC OTLP exporter at the agents' version, 1.45.1.

**Alternative.** Return the redacted messages to the agent in headers. Headers have size limits, and the redacted
text would travel back through the agent. Rejected.

## Risks / Trade-offs

- **[Decision-service latency on every gateway call]** → A cached resolver (D2). The policy engine is in-process
  regex, so typical policies add microseconds. `person` detection is the slowest and is opt-in per policy.
- **[A grant leaking from a test spawn]** → It is bound to one agent, expires with the spawn, is revoked on exit,
  stored hashed and passed only through the child's environment. The worst case is one agent's own staged revision
  being used for at most the spawn timeout.
- **[Owners mistake `output` for enforcement]** → The audit-only badge is shown in the editor, revision view and
  turn page. `deny` is labelled "flags", never "blocks".
- **[Redaction degrades answers]** (for example, an email the agent must reply to) → Owners trial policies in the
  Test console under staged revisions, or in monitor mode.
- **[BREAKING settings API]** → A clear `409 governance_in_spec` names the new endpoint. The UI moves in the same
  release.
- **[Cache drift between columns and revision]** → Columns are written only by promote, rollback and migration,
  in the same transaction as the status change.
- **[Bypass]** remains: agents that skip the gateway or connectors are not governed. Reconciliation still marks
  their turns `partial`/`ungoverned`.

## Migration Plan

1. Deploy backend, gateway and SDK together. The gateway forwards an unknown header harmlessly, and an old SDK
   simply never sends grants or redaction attributes.
2. Run the Alembic migration, which creates revision 1 for external agents. Check that the decision count per
   decision type is unchanged over the next hour.
3. Ship the UI with Data governance moved to the Governance spec tab.
4. Rollback: downgrade the migration and redeploy the previous backend. The `agent` columns still hold the live
   values.

## Open Questions

- Should the agents list show an external agent's active governance revision number next to its governance status?
  It's cosmetic and can be added in the UI task without changing behaviour.
