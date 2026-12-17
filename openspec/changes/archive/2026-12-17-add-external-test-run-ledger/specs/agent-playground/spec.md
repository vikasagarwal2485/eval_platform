## MODIFIED Requirements

### Requirement: A spawn's progress streams live to the UI
The system SHALL show a spawn's result in the agent's Test console when the spawn returns. The result SHALL include:
- the process outcome;
- each turn it produced, with its answer, control-plane decisions and trace.

The spawn SHALL be kept as a test run on the agent's Runs tab, so its result can be reopened after the page is left.
A spawn of the live revision with no system prompt or skills is live traffic and SHALL appear in the live feed. Any
other spawn is test traffic, and the live feed SHALL NOT show it.

#### Scenario: The user watches their own spawn complete
- **WHEN** the user runs an agent from the Test console and keeps the page open
- **THEN** the page shows the process outcome and the resulting turn with its decisions without a manual refresh

#### Scenario: Closing and reopening the page still shows the result
- **WHEN** the user navigates away before a spawn finishes and returns to the agent afterward
- **THEN** the completed run, with its turn, is listed on the agent's Runs tab

## ADDED Requirements

### Requirement: Playground eligibility is set from Agent settings and used from the Test console
An external agent's Settings SHALL let the user select the catalog flavor matching its kind and enable the
Playground. Settings SHALL also let the user rotate the agent's Playground credentials and disable it. The agent's
page SHALL NOT have a separate Playground tab. Spawning SHALL happen from the Test console, which SHALL accept an
optional system prompt and any registered skills, passed to the script as its `--system-prompt` and `--skill` flags.
An unknown skill name SHALL be rejected before anything is spawned.

#### Scenario: Enabling from Settings
- **WHEN** the user opens an external `qa` agent's Settings, selects the `qa` flavor and enables the Playground
- **THEN** the agent becomes playground-eligible and its Test console can run it

#### Scenario: An unknown skill is rejected
- **WHEN** a Test console run names the skill `nope`, which is not registered
- **THEN** the request is rejected as `unknown_skill` and no script is started
