"""The `TaskCatalog` document (spec `agent-harness-task-catalog`; design.md D1).

A catalog says what a request to a hosted router can be, independent of which classifier produces the signals:
guards (evaluated before routing), intents (each picking a target agent kind, with its own domain vocabulary),
difficulty bands (named ranges covering [0, 1]; they pick tiers, not agents), overrides (intent x band -> another
kind) and signal maps (how a custom-kind classifier's heads and labels translate into the catalog).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.harness.hashing import content_hash

API_VERSION = "harness/v1"
_ID = r"^[a-z][a-z0-9_-]{0,63}$"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class Guard(_Strict):
    id: str = Field(pattern=_ID)
    description: str = Field(min_length=1, description="What the guard catches (shown to a chat-model classifier).")
    action: Literal["short_circuit"] = "short_circuit"
    response: str = Field(min_length=1, description="The turn's answer when the guard triggers.")


class Intent(_Strict):
    description: str = Field(min_length=1)
    examples: list[str] = []
    target_kind: str = Field(min_length=1, description="The kind of agent this intent is handed to.")
    domains: list[str] = Field(default=[], description="This intent's subject vocabulary (optional).")


class DefaultAction(_Strict):
    action: Literal["error"] = "error"


class Band(_Strict):
    id: str = Field(pattern=_ID)
    from_: float = Field(alias="from", ge=0, le=1)
    to: float = Field(ge=0, le=1)


EstimateMethod = Literal["classifier", "llm", "heuristic"]
DEFAULT_ESTIMATE: list[str] = ["llm", "heuristic"]


class Difficulty(_Strict):
    bands: list[Band] = Field(min_length=1)
    # design.md D15: where difficulty comes from, tried in order - a classifier head mapped to a score, a chat model's
    # estimate (accepted only at or above `llm_min_confidence` when one is set), the heuristic. Both fields are left
    # out of the stored form at their defaults, so catalogs saved before they existed keep their hash.
    estimate: list[EstimateMethod] = Field(
        default_factory=lambda: list(DEFAULT_ESTIMATE), min_length=1,
        exclude_if=lambda v: list(v) == DEFAULT_ESTIMATE,
        description="Difficulty estimation methods, tried in order.",
    )
    llm_min_confidence: float | None = Field(
        default=None, ge=0, le=1, exclude_if=lambda v: v is None,
        description="An LLM difficulty estimate must state at least this confidence to be used.",
    )


class Override(_Strict):
    intent: str
    band: str
    target_kind: str = Field(min_length=1)


class SignalMap(_Strict):
    """One custom-kind classifier head translated into exactly one of: a guard (triggered by one `label`), an intent
    (label -> intent id), a domain (label -> domain id) or a difficulty (label -> score)."""

    head: str = Field(min_length=1, description="A classifier head: a key of its `/classify` results.")
    description: str | None = Field(default=None, exclude_if=lambda v: v is None,
                                    description="What the head tells apart (documentation only).")
    guard: str | None = None
    # `when` is the earlier name; stored catalog versions still use it and load unchanged
    label: str | None = Field(default=None, validation_alias=AliasChoices("label", "when"),
                              description="For a guard: the head's label that triggers it.")
    intent: dict[str, str] | None = None
    domain: dict[str, str] | None = None
    difficulty: dict[str, float] | None = Field(default=None, exclude_if=lambda v: v is None,
                                                description="label -> difficulty score in [0, 1]")
    min_confidence: float | None = Field(default=None, ge=0, le=1)

    @model_validator(mode="after")
    def _one_target(self) -> SignalMap:
        targets = [t for t in ("guard", "intent", "domain", "difficulty") if getattr(self, t) is not None]
        if len(targets) != 1:
            raise ValueError(
                "a signal map translates a head into exactly one of `guard`, `intent`, `domain` or `difficulty`")
        if self.guard is not None and not self.label:
            raise ValueError("a guard signal map needs `label`: the head's label that triggers the guard")
        if self.guard is None and self.label is not None:
            raise ValueError("`label` belongs to a guard signal map; the other maps are keyed by label")
        return self


class TaskCatalog(_Strict):
    apiVersion: str
    kind: Literal["TaskCatalog"]
    name: str = Field(pattern=_ID)
    description: str = ""
    guards: list[Guard] = []
    intents: dict[str, Intent] = Field(min_length=1)
    default: DefaultAction = DefaultAction()
    difficulty: Difficulty
    overrides: list[Override] = []
    signals: list[SignalMap] = []

    @model_validator(mode="after")
    def _api_version(self) -> TaskCatalog:
        if self.apiVersion != API_VERSION:
            raise ValueError(f"unsupported apiVersion {self.apiVersion!r}; the supported version is {API_VERSION!r}")
        return self

    # ---------------------------------------------------------------- helpers
    def normalized(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True)

    def hash(self) -> str:
        return content_hash(self.normalized())

    def bands_sorted(self) -> list[Band]:
        return sorted(self.difficulty.bands, key=lambda b: b.from_)

    def band_of(self, difficulty: float) -> str:
        bands = self.bands_sorted()
        for band in bands:
            if band.from_ <= difficulty < band.to:
                return band.id
        return bands[-1].id  # the last band is closed at 1

    def all_domains(self) -> set[str]:
        return {d for intent in self.intents.values() for d in intent.domains}

    def kind_for(self, intent: str, band: str) -> str:
        """The catalog kind for (intent, band): the first matching override, else the intent's own target kind."""
        for o in self.overrides:
            if o.intent == intent and o.band == band:
                return o.target_kind
        return self.intents[intent].target_kind

    def kinds(self) -> set[str]:
        """Every target kind this catalog can route to (intents' kinds plus overrides')."""
        return {i.target_kind for i in self.intents.values()} | {o.target_kind for o in self.overrides}


# ------------------------------------------------------------------ validation
@dataclass(frozen=True)
class CatalogReport:
    ok: bool
    issues: list
    catalog: TaskCatalog | None = None
    hash: str | None = None

    def as_dict(self) -> dict:
        return {"ok": self.ok, "errors": [i.as_dict() for i in self.issues], "hash": self.hash}


def structural_issues(cat: TaskCatalog) -> list:
    from app.harness.validate import Issue

    issues: list[Issue] = []

    seen: set[str] = set()
    for i, g in enumerate(cat.guards):
        if g.id in seen:
            issues.append(Issue(f"guards[{i}].id", f"duplicate guard id '{g.id}'", "duplicate_id"))
        seen.add(g.id)
    for iid, intent in cat.intents.items():
        if not re.match(_ID, iid):
            issues.append(Issue(f"intents.{iid}", f"intent id '{iid}' must be lowercase letters, digits, '-' or '_'",
                                "invalid_id"))
        if len(set(intent.domains)) != len(intent.domains):
            issues.append(Issue(f"intents.{iid}.domains", "domains must be unique", "duplicate_id"))
        for j, d in enumerate(intent.domains):
            if not re.match(_ID, d):
                issues.append(Issue(f"intents.{iid}.domains[{j}]", f"domain '{d}' must be a lowercase id", "invalid_id"))

    # bands: unique, each non-empty, together exactly covering [0, 1] with no gap or overlap
    bands = cat.bands_sorted()
    ids = [b.id for b in cat.difficulty.bands]
    if len(set(ids)) != len(ids):
        issues.append(Issue("difficulty.bands", "band ids must be unique", "duplicate_id"))
    for b in bands:
        if b.from_ >= b.to:
            issues.append(Issue("difficulty.bands", f"band '{b.id}' is empty ({b.from_:g} >= {b.to:g})", "bands"))
    if bands and bands[0].from_ != 0:
        issues.append(Issue("difficulty.bands", f"the bands leave [0, {bands[0].from_:g}) uncovered", "bands"))
    if bands and bands[-1].to != 1:
        issues.append(Issue("difficulty.bands", f"the bands leave [{bands[-1].to:g}, 1] uncovered", "bands"))
    for a, b in zip(bands, bands[1:], strict=False):
        if b.from_ > a.to:
            issues.append(Issue("difficulty.bands", f"the bands leave [{a.to:g}, {b.from_:g}) uncovered", "bands"))
        elif b.from_ < a.to:
            issues.append(Issue("difficulty.bands", f"bands '{a.id}' and '{b.id}' overlap", "bands"))

    estimate = cat.difficulty.estimate
    if len(set(estimate)) != len(estimate):
        issues.append(Issue("difficulty.estimate", "estimation methods must not repeat", "duplicate_id"))

    band_ids = set(ids)
    pairs: set[tuple[str, str]] = set()
    for i, o in enumerate(cat.overrides):
        if o.intent not in cat.intents:
            issues.append(Issue(f"overrides[{i}].intent", f"unknown intent '{o.intent}'", "unknown_reference"))
        if o.band not in band_ids:
            issues.append(Issue(f"overrides[{i}].band", f"unknown band '{o.band}'", "unknown_reference"))
        if (o.intent, o.band) in pairs:
            issues.append(Issue(f"overrides[{i}]", f"duplicate override for ({o.intent}, {o.band})", "duplicate_id"))
        pairs.add((o.intent, o.band))

    guard_ids = {g.id for g in cat.guards}
    domains = cat.all_domains()
    for i, m in enumerate(cat.signals):
        if m.guard is not None and m.guard not in guard_ids:
            issues.append(Issue(f"signals[{i}].guard", f"unknown guard '{m.guard}'", "unknown_reference"))
        for label, target in (m.intent or {}).items():
            if target not in cat.intents:
                issues.append(Issue(f"signals[{i}].intent.{label}", f"unknown intent '{target}'", "unknown_reference"))
        for label, score in (m.difficulty or {}).items():
            if not 0 <= score <= 1:
                issues.append(Issue(f"signals[{i}].difficulty.{label}", f"difficulty score {score:g} is outside [0, 1]",
                                    "difficulty_score"))
        for label, target in (m.domain or {}).items():
            if target not in domains:
                issues.append(Issue(f"signals[{i}].domain.{label}",
                                    f"domain '{target}' is not declared by any intent", "unknown_reference"))
    return issues


def validate_catalog(source: str | bytes | dict) -> CatalogReport:
    from app.harness.validate import _schema_issues, parse_document

    doc, issues = parse_document(source)
    if doc is None:
        return CatalogReport(False, issues)
    try:
        cat = TaskCatalog.model_validate(doc)
    except ValidationError as exc:
        return CatalogReport(False, _schema_issues(exc))
    issues = structural_issues(cat)
    return CatalogReport(not issues, issues, cat, cat.hash())


def require_catalog(source) -> TaskCatalog:
    from app.harness.validate import SpecInvalid

    report = validate_catalog(source)
    if not report.ok:
        raise SpecInvalid(report.issues)
    return report.catalog  # type: ignore[return-value]
