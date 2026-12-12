# reference-catalog-routers Specification

## Purpose

Ships the reference default router on the shared task catalog with the local classifier, plus a validated example
of the same catalog driven by a chat-model classifier, so teams can choose a classifier without changing routing
logic.

## Requirements

### Requirement: The reference default router routes by the catalog with the local classifier
The `default-router-agent` reference spec SHALL use catalog rules with the shipped catalog, and its classifier slot
SHALL name the local `@classifier_model/classifier_model`. It SHALL hand off to the tiered `chatbot` and
`reasoning` agents, and SHALL map the catalog's other kinds (`qa`, `generation`, `classification`) to `chatbot` in
its `kind_map`. A team that registers dedicated agents of those kinds SHALL be able to route to them by adding them
as hand-off targets and removing the `kind_map` entries, with no catalog change. The seeding command SHALL register
it this way where it is not yet registered. It SHALL NOT modify an already-registered agent, which moves to catalog
rules only through a revision an operator creates and promotes.

#### Scenario: Seeding registers the catalog router
- **WHEN** the seeding command runs on a fresh platform
- **THEN** the catalog is at version 1, and `default-router-agent` validates with catalog rules and the local
  classifier

#### Scenario: An existing registration is left alone
- **WHEN** the seeding command runs where `default-router-agent` is already registered with connector rules
- **THEN** that agent and its revisions are unchanged

### Requirement: A chat-model classifier example uses the same catalog
The platform SHALL ship a validated example spec, `default-router-llm`, identical in catalog, hand-off targets and
routing to `default-router-agent` except:
- its classifier slot names an Azure OpenAI chat model;
- it declares the local classifier as its `shadow_classifier`.

The example SHALL NOT be registered by the seeding command.

#### Scenario: The example differs only in its classifier
- **WHEN** the two reference specs are compared
- **THEN** they differ only in name, description, the classifier slot and the shadow classifier slot

### Requirement: Existing routers and reference specs are untouched
This change SHALL NOT modify any file under `agents/`, `classifier-router-agent-hosted`'s spec or any reference spec
other than `default-router.yaml`.

#### Scenario: Parity is unchanged
- **WHEN** the parity suite runs after this change
- **THEN** every existing case passes without modification
