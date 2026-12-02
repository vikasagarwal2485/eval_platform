"""Spec validation (spec `agent-harness-spec`): structure, cross-field rules and platform state.

Three layers, all reporting `Issue(path, message, rule)` and all reporting *every* violation rather than the first:

1. `parse_document` + the Pydantic models in `spec.py` - shape, types, unknown fields, `apiVersion`.
2. `structural_issues` - rules that need the whole document but no database: profile/driver agreement, model slot
   usage, template variables, unique ids, policy hooks, declared connectors, routing rules.
3. `platform_issues` - rules against current platform state: skills, connectors and tools, model providers per data
   classification, org budget caps and required policies, evaluation-gate suites, hand-off targets.

`validate_document` runs all three; a spec is storable only when it reports no issue.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from typing import Any

import yaml
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app import repo
from app.harness import templating
from app.harness.hashing import content_hash
from app.harness.org_policy import OrgBaseline
from app.harness.spec import (
    POLICY_HOOKS,
    PROFILE_DRIVERS,
    AgentSpec,
    ConnectorRules,
    InlineRules,
    LlmStep,
    OutputSchemaPolicy,
    PatternGuardPolicy,
    PipelineDriver,
    RouterDriver,
    SingleShotDriver,
    TieredSlot,
    ToolStep,
)
from app.providers.refs import is_cloud_ref, parse_ref
from app.schemas import declared_model_fallback_ref, declared_model_ref


@dataclass(frozen=True)
class Issue:
    path: str
    message: str
    rule: str

    def as_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass
class ValidationReport:
    ok: bool
    issues: list[Issue]
    spec: AgentSpec | None = None
    spec_hash: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "errors": [i.as_dict() for i in self.issues], "spec_hash": self.spec_hash}


class SpecInvalid(ValueError):
    """Raised by callers that need a valid spec (registration, new revision) - carries every issue."""

    def __init__(self, issues: list[Issue]):
        super().__init__("; ".join(f"{i.path}: {i.message}" for i in issues) or "invalid spec")
        self.issues = issues


# ------------------------------------------------------------------ layer 1: parse + schema
def parse_document(source: str | bytes | dict) -> tuple[dict | None, list[Issue]]:
    """A spec given as YAML text, JSON text or an already-parsed object. YAML is a superset of JSON, so one parser
    serves both - which is what makes the two forms of the same content identical."""
    if isinstance(source, dict):
        return source, []
    try:
        doc = yaml.safe_load(source)
    except yaml.YAMLError as exc:
        return None, [Issue("", f"not valid YAML or JSON: {exc}", "parse")]
    if not isinstance(doc, dict):
        return None, [Issue("", "a spec must be a YAML/JSON object (mapping)", "parse")]
    return doc, []


# Pydantic puts union-member tags into error locations (`driver.pipeline.steps[0].llm.prompt`); these are dropped so
# a path names only the document's own keys.
_UNION_TAGS = {
    "single_shot", "pipeline", "router", "llm", "tool", "input_length", "pattern_guard", "pii", "output_schema",
    "str", "DeclaredModelSpec", "InlineRules", "ConnectorRules", "CatalogRules", "slot_ref", "slot_object",
    "slot_tiers", "RoutingInstructions",
}


def _path(loc: tuple) -> str:
    out = ""
    for part in loc:
        if isinstance(part, int):
            out += f"[{part}]"
        elif isinstance(part, str) and part in _UNION_TAGS:
            continue
        elif isinstance(part, str) and part.startswith(("function-", "tagged-union[", "union[")):
            continue
        else:
            out += ("." if out else "") + str(part)
    return out


def _schema_issues(exc: ValidationError) -> list[Issue]:
    issues: list[Issue] = []
    seen: set[tuple[str, str]] = set()
    for err in exc.errors():
        path = _path(err["loc"])
        if err["type"] == "extra_forbidden":
            message, rule = f"unknown field '{err['loc'][-1]}' (not part of harness/v1)", "unknown_field"
        else:
            message, rule = err["msg"].removeprefix("Value error, "), "schema"
        key = (path, message)
        if key in seen:
            continue
        seen.add(key)
        issues.append(Issue(path, message, rule))
    return issues


def parse_spec(doc: dict) -> tuple[AgentSpec | None, list[Issue]]:
    try:
        return AgentSpec.model_validate(doc), []
    except ValidationError as exc:
        return None, _schema_issues(exc)


# ------------------------------------------------------------------ layer 2: structural cross-checks
def _slot_uses(spec: AgentSpec) -> list[tuple[str, str]]:
    """Every (path, slot) the driver names."""
    d = spec.driver
    if isinstance(d, SingleShotDriver):
        uses = [("driver.model", d.model)]
    elif isinstance(d, PipelineDriver):
        uses = [(f"driver.steps[{i}].model", s.model) for i, s in enumerate(d.steps) if isinstance(s, LlmStep)]
    else:
        uses = [("driver.classifier", d.classifier), ("driver.routing_model", d.routing_model)]
        if d.shadow_classifier is not None and d.shadow_classifier in spec.models:
            uses.append(("driver.shadow_classifier", d.shadow_classifier))  # slot form; a model reference is a model
    if spec.tiering is not None and spec.tiering.estimator is not None:
        uses.append(("tiering.estimator.model", spec.tiering.estimator.model))
    for slot, target in spec.governance.policy_fallbacks.items():
        uses.append((f"governance.policy_fallbacks.{slot}", target))  # a fallback slot counts as used
    return uses


def _declared_tools(spec: AgentSpec) -> dict[str, set[str]]:
    return {c.name: set(c.tools) for c in spec.connectors}


def _check_tool_use(spec: AgentSpec, path: str, connector: str, tool: str, issues: list[Issue]) -> None:
    declared = _declared_tools(spec)
    if connector not in declared:
        issues.append(Issue(path, f"connector '{connector}' is not declared in the spec's connectors", "undeclared_connector"))
    elif tool not in declared[connector]:
        issues.append(
            Issue(path, f"tool '{tool}' is not in the spec's tool list for connector '{connector}'", "undeclared_tool")
        )


def structural_issues(spec: AgentSpec) -> list[Issue]:
    issues: list[Issue] = []
    d = spec.driver

    # profile <-> driver
    permitted = PROFILE_DRIVERS[spec.profile]
    if d.type not in permitted:
        issues.append(
            Issue(
                "driver.type",
                f"profile '{spec.profile}' permits driver(s) {', '.join(permitted)}, not '{d.type}'",
                "profile_driver",
            )
        )

    # model references (primary and fallback validated the same way, like registration; every tier the same way)
    for path, _key, entry in spec.model_entries():
        try:
            parse_ref(declared_model_ref(entry))
        except ValueError as exc:
            issues.append(Issue(path, str(exc), "invalid_model_ref"))
        fb = declared_model_fallback_ref(entry)
        if fb is not None:
            try:
                parse_ref(fb)
            except ValueError as exc:
                issues.append(Issue(f"{path}.fallback", str(exc), "invalid_model_ref"))

    issues += _tier_issues(spec)

    # slots: every named slot declared, every declared slot used
    uses = _slot_uses(spec)
    for path, slot in uses:
        if slot not in spec.models:
            issues.append(Issue(path, f"model slot '{slot}' is not declared in models", "undeclared_slot"))
    used = {slot for _, slot in uses}
    for slot in spec.models:
        if slot not in used:
            issues.append(Issue(f"models.{slot}", f"model slot '{slot}' is never used by the driver", "unused_slot"))

    # pipeline: unique ids, template variables, output step, tool steps
    if isinstance(d, PipelineDriver):
        ids = [s.id for s in d.steps]
        seen: set[str] = set()
        for i, sid in enumerate(ids):
            if sid in seen:
                issues.append(Issue(f"driver.steps[{i}].id", f"duplicate step id '{sid}'", "duplicate_step_id"))
            seen.add(sid)
        for i, step in enumerate(d.steps):
            earlier = set(ids[:i])
            templates: list[tuple[str, str]] = []
            if isinstance(step, LlmStep):
                templates.append((f"driver.steps[{i}].prompt", step.prompt))
            else:
                templates += [(f"driver.steps[{i}].arguments", t) for t in templating.template_strings(step.arguments)]
                _check_tool_use(spec, f"driver.steps[{i}]", step.connector, step.tool, issues)
            for path, template in templates:
                try:
                    variables = templating.variables(template)
                except templating.TemplateError as exc:
                    issues.append(Issue(path, str(exc), "template_variable"))
                    continue
                for var in variables:
                    if var.step is None or var.step in earlier:
                        continue
                    if var.step in ids:
                        issues.append(
                            Issue(
                                path,
                                f"step '{step.id}' references the output of step '{var.step}', which runs after it",
                                "template_variable",
                            )
                        )
                    else:
                        issues.append(
                            Issue(path, f"template variable {{{var.raw}}} names no earlier step", "template_variable")
                        )
        if d.output is not None and d.output not in ids:
            issues.append(Issue("driver.output", f"output step '{d.output}' is not a step id", "unknown_output_step"))
        if spec.profile == "qa" and not any(
            isinstance(s, ToolStep) and s.connector in _declared_tools(spec) for s in d.steps
        ):
            issues.append(
                Issue(
                    "driver.steps",
                    "a Q&A agent must retrieve through a declared connector: add a `tool` step using one",
                    "qa_retrieval",
                )
            )

    # router: rules and hand-offs
    if isinstance(d, RouterDriver):
        # add-harness-task-catalog (design.md D4): catalog rules generate their routing contract; the other forms
        # still need routing instructions, and the catalog-only fields mean nothing without a catalog.
        if not d.uses_catalog():
            if d.routing is None:
                issues.append(Issue("driver.routing", "inline and connector rules need routing instructions",
                                    "routing_required"))
            if d.kind_map:
                issues.append(Issue("driver.kind_map", "kind_map applies only to catalog rules", "catalog_only"))
            if d.shadow_classifier is not None:
                issues.append(Issue("driver.shadow_classifier", "a shadow classifier applies only to catalog rules",
                                    "catalog_only"))
        for kind, target in d.kind_map.items():
            if not kind or not target:
                issues.append(Issue(f"driver.kind_map.{kind}", "kind_map entries need a kind on both sides",
                                    "kind_map"))
        if isinstance(d.rules, ConnectorRules):
            _check_tool_use(spec, "driver.rules", d.rules.connector, d.rules.tool, issues)
        if isinstance(d.rules, InlineRules):
            for i, rule in enumerate(d.rules.inline):
                if rule.action == "short_circuit" and not rule.response:
                    issues.append(
                        Issue(f"driver.rules.inline[{i}].response", "a short_circuit rule needs a response", "route_rule")
                    )
                if rule.action == "handoff" and (rule.target_kind or "reasoning") not in d.handoff_kinds:
                    issues.append(
                        Issue(
                            f"driver.rules.inline[{i}].target_kind",
                            f"hand-off kind '{rule.target_kind or 'reasoning'}' is not in driver.handoff_kinds",
                            "route_rule",
                        )
                    )
        if len(set(d.handoff_targets)) != len(d.handoff_targets):
            issues.append(Issue("driver.handoff_targets", "hand-off targets must be distinct", "handoff_targets"))
        if spec.name in d.handoff_targets:
            issues.append(Issue("driver.handoff_targets", "a router cannot hand off to itself", "handoff_targets"))
        if d.handoff_kinds and not d.handoff_targets:
            issues.append(
                Issue("driver.handoff_targets", "hand-off kinds are allowed but no hand-off target is named", "handoff_targets")
            )
    elif spec.profile != "router" and spec.connectors and not isinstance(d, PipelineDriver):
        issues.append(Issue("connectors", f"a '{d.type}' driver never calls a tool", "unused_connector"))

    # policies: unique ids, supported hooks, well-formed config
    seen_ids: set[str] = set()
    for i, policy in enumerate(spec.policies):
        if policy.id in seen_ids:
            issues.append(Issue(f"policies[{i}].id", f"duplicate policy id '{policy.id}'", "duplicate_policy_id"))
        seen_ids.add(policy.id)
        supported = POLICY_HOOKS[policy.type]
        for hook in policy.hooks:
            if hook not in supported:
                issues.append(
                    Issue(
                        f"policies[{i}].hooks",
                        f"policy type '{policy.type}' does not support hook '{hook}' (supported: {', '.join(supported)})",
                        "unsupported_hook",
                    )
                )
    from app.harness.policies.entities import unavailable_policies

    for i, message in unavailable_policies(spec.policies):
        issues.append(Issue(f"policies[{i}].config.types", message, "pii_detector_unavailable"))
    for i, policy in enumerate(spec.policies):
        if isinstance(policy, PatternGuardPolicy):
            for j, pattern in enumerate(policy.config.patterns):
                try:
                    re.compile(pattern)
                except re.error as exc:
                    issues.append(Issue(f"policies[{i}].config.patterns[{j}]", f"invalid regex: {exc}", "policy_config"))
        if isinstance(policy, OutputSchemaPolicy):
            labels = policy.config.labels if policy.config.labels is not None else spec.output.labels
            schema = policy.config.json_schema if policy.config.json_schema is not None else spec.output.json_schema
            if not labels and schema is None:
                issues.append(
                    Issue(
                        f"policies[{i}].config",
                        "output_schema needs labels or a json_schema (in its config or the spec's output section)",
                        "policy_config",
                    )
                )

    # output section
    if spec.profile == "classification" and not spec.output.labels:
        issues.append(
            Issue("output.labels", "a classification agent needs its label set (output.labels)", "classification_labels")
        )
    if spec.output.labels is not None and len({x.strip().lower() for x in spec.output.labels}) != len(spec.output.labels):
        issues.append(Issue("output.labels", "labels must be unique (case-insensitively)", "classification_labels"))
    if spec.output.json_schema is not None:
        try:
            Draft202012Validator.check_schema(spec.output.json_schema)
        except SchemaError as exc:
            issues.append(Issue("output.json_schema", f"not a valid JSON Schema: {exc.message}", "output_schema"))
    return issues


def _tier_issues(spec: AgentSpec) -> list[Issue]:
    """add-tiered-model-routing (spec `agent-harness-model-tiers`, design.md D1)."""
    issues: list[Issue] = []
    for slot in spec.models:
        if "__" in slot:
            issues.append(Issue(f"models.{slot}", "slot names may not contain '__' (reserved for tier keys)", "reserved_slot_name"))
    tiered = spec.tiered_slots()
    for slot, entry in tiered.items():
        path = f"models.{slot}"
        tiers = entry.ordered_tiers()
        if entry.default not in entry.tiers:
            issues.append(Issue(f"{path}.default", f"default tier '{entry.default}' is not declared (declared: {', '.join(tiers)})", "tier_default"))
        th = entry.thresholds
        if len(th) != len(tiers) - 1:
            issues.append(
                Issue(
                    f"{path}.thresholds",
                    f"{len(tiers)} tiers need exactly {len(tiers) - 1} threshold(s), one between each adjacent pair; got {len(th)}",
                    "tier_thresholds",
                )
            )
        if any(not (0 < t <= 1) for t in th):
            issues.append(Issue(f"{path}.thresholds", "thresholds must lie in (0, 1]", "tier_thresholds"))
        if any(b < a for a, b in zip(th, th[1:], strict=False)):
            issues.append(Issue(f"{path}.thresholds", "thresholds must be non-decreasing", "tier_thresholds"))
    if spec.governance.policy_fallbacks:
        # design.md D3: still honoured for stored revisions, rejected for new ones
        issues.append(Issue("governance.policy_fallbacks", "deprecated: declare `policy_fallback` on the slot's model "
                            "instead, e.g. routing: {model: '@azure-openai/o3-mini', policy_fallback: gemma4:e4b}",
                            "deprecated_field"))
    d = spec.driver
    if isinstance(d, RouterDriver) and d.classifier in tiered:
        issues.append(Issue(f"models.{d.classifier}", "the router's classifier slot cannot be tiered", "tier_classifier"))
    if spec.tiering is not None:
        if not tiered:
            issues.append(Issue("tiering", "tiering is set but no model slot declares tiers", "tiering_unused"))
        est = spec.tiering.estimator
        if est is not None and est.model in tiered:
            issues.append(Issue("tiering.estimator.model", f"the estimator slot '{est.model}' must not be tiered", "tier_estimator"))
    return issues


# ------------------------------------------------------------------ layer 3: platform state
def provider_tags(session: Session, ref: str) -> tuple[set[str], str | None]:
    """The names a model reference's provider can be allowed by in the org baseline (its registered name plus
    `local`/`custom` for those kinds), or an error when it names an unregistered provider."""
    if not is_cloud_ref(ref):
        return {"local"}, None
    try:
        model_ref = parse_ref(ref)
    except ValueError as exc:
        return set(), str(exc)
    provider = repo.get_provider_by_name(session, model_ref.provider)
    if provider is None:
        return set(), f"no registered provider named '{model_ref.provider}'"
    tags = {provider.name}
    if provider.kind == "ollama":
        tags.add("local")
    if provider.kind == "custom":
        tags.add("custom")
    return tags, None


_BUDGET_FIELDS = (
    "max_llm_calls", "max_tool_calls", "max_total_tokens", "max_cost_usd", "timeout_s", "max_handoff_depth",
    "max_concurrent_turns",
)


def platform_issues(session: Session, spec: AgentSpec, org: OrgBaseline, *, agent_name: str | None = None) -> list[Issue]:
    from app.harness import connectors as connector_store  # local: connectors imports validate's Issue

    issues: list[Issue] = []

    for i, skill in enumerate(spec.instructions.skills):
        if repo.get_skill_by_name(session, skill) is None:
            issues.append(Issue(f"instructions.skills[{i}]", f"no skill named '{skill}' exists", "unknown_skill"))

    for i, use in enumerate(spec.connectors):
        row = connector_store.get_by_name(session, use.name)
        if row is None:
            issues.append(Issue(f"connectors[{i}].name", f"no connector named '{use.name}' is registered", "unknown_connector"))
            continue
        if not row.enabled:
            issues.append(Issue(f"connectors[{i}].name", f"connector '{use.name}' is disabled", "connector_disabled"))
        if not org.connector_allowed(use.name):
            issues.append(
                Issue(f"connectors[{i}].name", f"connector '{use.name}' is not allowed by the org baseline", "org_connector")
            )
        for j, tool in enumerate(use.tools):
            if tool not in (row.tools or []):
                issues.append(
                    Issue(
                        f"connectors[{i}].tools[{j}]",
                        f"tool '{tool}' is not on connector '{use.name}'s allowlist",
                        "tool_not_allowed",
                    )
                )

    classification = spec.governance.data_classification
    allowed_paths = _allowed_model_paths(session, spec, org, classification)
    for entry_path, _key, entry in spec.model_entries():
        refs = [(entry_path, declared_model_ref(entry))]
        fb = declared_model_fallback_ref(entry)
        if fb is not None:
            refs.append((f"{entry_path}.fallback", fb))
        for path, ref in refs:
            tags, err = provider_tags(session, ref)
            if err:
                issues.append(Issue(path, err, "unknown_provider"))
            elif path == entry_path and entry_path not in allowed_paths and _covered_by_fallback(
                spec, entry_path, allowed_paths
            ):
                # add-classification-aware-model-routing (design.md D6): never called for this classification - the
                # runtime uses the slot's allowed tier or policy fallback instead.
                continue
            elif not org.provider_allowed(classification, tags):
                provider = sorted(tags - {"local", "custom"}) or sorted(tags)
                issues.append(
                    Issue(
                        path,
                        f"provider '{provider[0]}' is not allowed for '{classification}' data by the org baseline",
                        "org_provider",
                    )
                )

    d = spec.driver
    catalog_mode = isinstance(d, RouterDriver) and d.uses_catalog()
    if (isinstance(d, RouterDriver) and not catalog_mode and d.classifier in spec.models
            and not isinstance(spec.models[d.classifier], TieredSlot)):
        from app.core.gateway_sync import custom_kind_endpoint

        if custom_kind_endpoint(session, declared_model_ref(spec.models[d.classifier])) is None:
            issues.append(
                Issue(
                    f"models.{d.classifier}",
                    "the router's classifier slot must name a model of a registered custom-kind provider",
                    "classifier_slot",
                )
            )
    custom_ok = d.classifier if isinstance(d, RouterDriver) else None
    for entry_path, key, entry in spec.model_entries():
        from app.core.gateway_sync import custom_kind_endpoint

        if key == custom_ok:
            continue
        if custom_kind_endpoint(session, declared_model_ref(entry)) is not None:
            if entry_path.endswith(".policy_fallback"):
                continue  # checked below with the policy-fallback rule
            if isinstance(d, RouterDriver) and ".tiers." not in entry_path:
                continue  # a router may keep other custom-kind slots (and a model-reference shadow), as before
            issues.append(Issue(entry_path, "a custom-kind model is not callable as a chat model", "custom_model_slot"))

    # add-classification-aware-model-routing (design.md D6): only a router's classifier may fall back to a custom-kind
    # classifier; any other slot's policy fallback must be callable as a chat model.
    from app.core.gateway_sync import custom_kind_endpoint as _custom

    for slot, entry in spec.models.items():
        fallback = getattr(entry, "policy_fallback", None)
        if fallback is None or (isinstance(d, RouterDriver) and slot == d.classifier):
            continue
        if _custom(session, fallback) is not None:
            issues.append(Issue(f"models.{slot}.policy_fallback", f"'{fallback}' is a custom-kind classifier, which only "
                                "a router's classifier slot can fall back to", "policy_fallback"))

    # add-shared-control-plane (design.md D8): the org can require every router to route by the shared task catalog
    if org.require_catalog_routing and isinstance(d, RouterDriver) and not d.uses_catalog():
        issues.append(Issue("driver.rules", "the org baseline requires routers to route through the shared task "
                            "catalog (rules: {catalog: tasks})", "catalog_routing_required"))

    caps = org.budget_caps
    for field in _BUDGET_FIELDS:
        value, cap = getattr(spec.budgets, field), getattr(caps, field)
        if value is not None and cap is not None and value > cap:
            issues.append(Issue(f"budgets.{field}", f"{value} exceeds the org cap of {cap}", "org_budget_cap"))

    declared_policies = {p.id: p for p in spec.policies}
    for pid in org.required_policies:
        p = declared_policies.get(pid)
        if p is None:
            issues.append(Issue("policies", f"the org baseline requires policy '{pid}'", "required_policy"))
        elif not p.enabled:
            issues.append(Issue("policies", f"required policy '{pid}' must not be disabled", "required_policy"))

    gate = spec.governance.eval_gate
    if gate is not None and repo_suite_by_name(session, gate.suite) is None:
        issues.append(Issue("governance.eval_gate.suite", f"no test suite named '{gate.suite}' exists", "unknown_suite"))
    if org.require_gate_on_promote and gate is None:
        issues.append(
            Issue("governance.eval_gate", "the org baseline requires an evaluation gate on every promotion", "org_gate")
        )

    if catalog_mode:
        issues += _catalog_router_issues(session, spec, agent_name)

    if isinstance(d, RouterDriver):
        targets = []
        for i, name in enumerate(d.handoff_targets):
            target = repo.get_agent_by_name(session, name)
            if target is None:
                issues.append(Issue(f"driver.handoff_targets[{i}]", f"no agent named '{name}' is registered", "handoff_target"))
                continue
            if (target.runtime or "external") != "hosted":
                issues.append(
                    Issue(
                        f"driver.handoff_targets[{i}]",
                        f"'{name}' is an external agent; the hosted runtime can only hand off to hosted agents",
                        "handoff_external",
                    )
                )
                continue
            if agent_name is not None and name == agent_name:
                continue  # already reported structurally
            targets.append(target)
        for kind in d.handoff_kinds:
            matching = [t.name for t in targets if t.kind == kind]
            if len(matching) != 1:
                detail = "none" if not matching else ", ".join(matching)
                issues.append(
                    Issue(
                        "driver.handoff_kinds",
                        f"hand-off kind '{kind}' must resolve to exactly one hosted target (found: {detail})",
                        "handoff_ambiguous" if matching else "handoff_unresolved",
                    )
                )
    return issues


def _allowed_model_paths(session: Session, spec: AgentSpec, org: OrgBaseline, classification: str) -> set[str]:
    out = set()
    for entry_path, _key, entry in spec.model_entries():
        tags, err = provider_tags(session, declared_model_ref(entry))
        if not err and org.provider_allowed(classification, tags):
            out.add(entry_path)
    return out


def _covered_by_fallback(spec: AgentSpec, entry_path: str, allowed_paths: set[str]) -> bool:
    """Whether a disallowed model is covered: another tier of its slot, or its slot's policy fallback, is allowed."""
    slot = entry_path.split(".")[1]
    entry = spec.models.get(slot)
    if isinstance(entry, TieredSlot) and any(
        f"models.{slot}.tiers.{t}" in allowed_paths for t in entry.ordered_tiers()
    ):
        return True
    if f"models.{slot}.policy_fallback" in allowed_paths:
        return True
    target = spec.governance.policy_fallbacks.get(slot)  # deprecated form (stored revisions)
    return target is not None and f"models.{target}" in allowed_paths


def _catalog_router_issues(session: Session, spec: AgentSpec, agent_name: str | None) -> list[Issue]:
    """add-harness-task-catalog (spec `agent-harness-catalog-routing`, "A router can route by the task catalog"): the
    catalog exists; every kind it can route to is covered by a hand-off target after `kind_map`; the routing model is
    a chat model. The classifier and shadow slots may be either a custom-kind model or a chat model."""
    from app.core.gateway_sync import custom_kind_endpoint
    from app.harness.catalog.resolve import coverage_issues
    from app.harness.catalog.store import CatalogNotFound, current, router_target_kinds

    d = spec.driver
    issues: list[Issue] = []
    try:
        cat, _ = current(session, d.rules.catalog)
    except CatalogNotFound as exc:
        issues.append(Issue("driver.rules.catalog", str(exc), "unknown_catalog"))
    else:
        targets = router_target_kinds(session, d.handoff_targets, exclude=agent_name or spec.name)
        for message in coverage_issues(cat, d.kind_map, targets):
            issues.append(Issue("driver.handoff_targets", message, "catalog_coverage"))
    routing = spec.models.get(d.routing_model)
    if routing is not None and not isinstance(routing, TieredSlot):
        if custom_kind_endpoint(session, declared_model_ref(routing)) is not None:
            issues.append(Issue(f"models.{d.routing_model}", "the routing model must be a chat model, not a custom-kind "
                                "classifier", "routing_slot"))
    return issues


def repo_suite_by_name(session: Session, name: str):
    from sqlalchemy import select

    from app.models import Suite

    return session.scalar(select(Suite).where(Suite.name == name))


# ------------------------------------------------------------------ all together
def validate_document(
    session: Session | None,
    source: str | bytes | dict,
    *,
    org: OrgBaseline | None = None,
    agent_name: str | None = None,
) -> ValidationReport:
    """Every layer that can run. `session=None` checks structure only (the offline/CLI case)."""
    doc, issues = parse_document(source)
    if doc is None:
        return ValidationReport(False, issues)
    spec, issues = parse_spec(doc)
    if spec is None:
        return ValidationReport(False, issues)
    issues = structural_issues(spec)
    if session is not None:
        if org is None:
            from app.harness.org_policy import current_baseline

            org = current_baseline(session)
        issues += platform_issues(session, spec, org, agent_name=agent_name)
    spec_hash = content_hash(spec.normalized())
    return ValidationReport(not issues, issues, spec if not issues else spec, spec_hash)


def require_valid(session: Session, source: str | bytes | dict, **kw) -> tuple[AgentSpec, str]:
    report = validate_document(session, source, **kw)
    if not report.ok:
        raise SpecInvalid(report.issues)
    return report.spec, report.spec_hash  # type: ignore[return-value]


def dumps(spec: AgentSpec) -> str:
    return json.dumps(spec.normalized(), indent=2)
