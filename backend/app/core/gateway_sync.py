"""Keeps the shared LLM gateway's per-agent model groups in sync with the `Agent` registry's
`declared_models` (design `add-gateway-model-sync`), instead of requiring them to be hand-authored
in the gateway's own `config.yaml`.

A sync attempt never raises and never blocks the agent create/update it's attached to - not every
agent depends on the gateway (`chatbot.py` still calls Ollama directly), so the gateway being
unreachable, unconfigured, or rejecting a request must never stop a registry write from
succeeding. Every outcome - per task type - is reported back as a `SyncResult` for the caller to
fold into its response; nothing here is persisted.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Agent, Provider
from app.providers.refs import is_cloud_ref, parse_ref
from app.schemas import declared_model_fallback_ref, declared_model_ref

logger = logging.getLogger(__name__)

# platform `Provider.kind` -> LiteLLM provider prefix. Verified against a running gateway while
# researching this change: LiteLLM's Azure integration uses `azure/`, not `azure-openai/` (the
# platform's own `kind` string) - openai and anthropic match directly. `ollama` (`add-ollama-provider-kind`)
# uses the same `ollama_chat` prefix the bare-local-ref branch below already uses - a registered Ollama
# model is exactly as local as an unregistered one, just reached via a different Ollama server/base_url.
_LITELLM_PROVIDER_PREFIX = {
    "openai": "openai",
    "anthropic": "anthropic",
    "azure-openai": "azure",
    "ollama": "ollama_chat",
}

_SLUG_RE = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True)
class SyncResult:
    status: str  # "ok" | "error" | "skipped" | "not_gateway_routed"
    detail: str | None = None

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"status": self.status}
        if self.detail:
            out["detail"] = self.detail
        return out


def agent_slug(name: str) -> str:
    """`<agent-slug>` half of a gateway group name (`add-litellm-gateway-infra`'s
    `<agent-slug>__<task-type>` convention) - a conservative kebab-case fold of the agent's
    registered name, never empty."""
    slug = _SLUG_RE.sub("-", name.lower()).strip("-")
    return slug or "agent"


def model_group_name(slug: str, task_type: str) -> str:
    return f"{slug}__{task_type}"


def fallback_group_name(slug: str, task_type: str) -> str:
    """The gateway group name for a declared model's optional fallback (`add-declared-model-fallback`) - a
    second, fully separate group alongside `model_group_name`'s primary one, named so a caller's per-request
    `fallbacks: [...]` can address it directly (design.md - 'Decisions': a real second group, not a second
    deployment load-balanced under the primary group's own name)."""
    return f"{model_group_name(slug, task_type)}__fallback"


def candidate_group_name(slug: str, task_type: str) -> str:
    """A staged revision's candidate group for a slot whose model differs from the active revision's
    (`add-config-first-agent-harness`, design.md D6) - lets a draft be tested on its own model before promotion."""
    return f"{slug}__candidate__{task_type}"


def candidate_fallback_group_name(slug: str, task_type: str) -> str:
    return f"{candidate_group_name(slug, task_type)}__fallback"


def to_litellm_params(session: Session, ref: str, params: dict[str, Any] | None, settings: Settings) -> dict[str, Any]:
    """Translates one platform model reference (`refs.py`'s bare-name or `@provider/model` format) into the
    `litellm_params` object the gateway's `/model/new`/`/model/update` expects. Never resolves a provider's
    actual key - only the name of the environment variable holding it, exactly as `KeyProvider` already does
    for the platform's own `ModelRouter`. Raises `ValueError` (caught by the caller, turned into an "error"
    `SyncResult`) if the reference names a provider that isn't registered, or a provider kind this platform
    doesn't know how to translate yet."""
    if not is_cloud_ref(ref):
        litellm_params: dict[str, Any] = {"model": f"ollama_chat/{ref}", "api_base": settings.ollama_base_url}
    else:
        model_ref = parse_ref(ref)
        provider = session.scalar(select(Provider).where(Provider.name == model_ref.provider))
        if provider is None:
            raise ValueError(f"no registered provider named '{model_ref.provider}'")
        prefix = _LITELLM_PROVIDER_PREFIX.get(provider.kind)
        if prefix is None:
            raise ValueError(f"no known LiteLLM provider prefix for provider kind '{provider.kind}'")
        litellm_params = {"model": f"{prefix}/{model_ref.model}"}
        if provider.kind == "ollama":
            # no key at all - and unlike the other kinds, this one needs an api_base even when the operator
            # left the provider's own base_url unset, since there's no LiteLLM-side default for ollama_chat
            # the way there is for openai/anthropic/azure's real cloud endpoints.
            litellm_params["api_base"] = provider.base_url or settings.ollama_base_url
        else:
            litellm_params["api_key"] = f"os.environ/{provider.key_env}"
            if provider.base_url:
                litellm_params["api_base"] = provider.base_url
        if provider.api_version:
            litellm_params["api_version"] = provider.api_version
    if params:
        litellm_params.update(params)
    return litellm_params


def custom_kind_endpoint(session: Session, ref: str) -> dict[str, str] | None:
    """`ref`'s connection info if it resolves to a registered `custom`-kind provider
    (`add-custom-model-provider-kind`) - a model with no gateway deployment to create, ever. `None` for every
    other case (a bare/local ref, an unregistered provider, or any other kind), leaving those entirely to
    `to_litellm_params`'s existing resolution and error handling, unchanged. Also reused by `GET
    /api/ingest/v1/whoami` (`app/api/ingest.py`) to decide, per declared task, whether to expose this
    connection info instead of a gateway group name - not private to this module."""
    if not is_cloud_ref(ref):
        return None
    try:
        model_ref = parse_ref(ref)
    except ValueError:
        return None
    provider = session.scalar(select(Provider).where(Provider.name == model_ref.provider))
    if provider is None or provider.kind != "custom":
        return None
    return {"base_url": provider.base_url or "", "model_id": model_ref.model}


def _existing_model_id(client: httpx.Client, group_name: str) -> tuple[str | None, bool]:
    """`(model_id, is_db_backed)` for `group_name` if the gateway already has a deployment under that name,
    else `(None, False)`. A statically configured (`config.yaml`) entry is reported as not db-backed, so the
    caller can refuse to overwrite it rather than silently fighting the static config on every sync."""
    resp = client.get("/model/info")
    resp.raise_for_status()
    for entry in resp.json().get("data", []):
        if entry.get("model_name") == group_name:
            info = entry.get("model_info") or {}
            return info.get("id"), bool(info.get("db_model"))
    return None, False


def _upsert_group(client: httpx.Client, group_name: str, litellm_params: dict[str, Any]) -> SyncResult:
    try:
        model_id, db_backed = _existing_model_id(client, group_name)
        if model_id is not None and not db_backed:
            return SyncResult(
                "error",
                f"'{group_name}' is statically configured in the gateway's own config.yaml - sync "
                "refuses to override it; remove it from config.yaml to let the registry manage it",
            )
        if model_id is None:
            resp = client.post("/model/new", json={"model_name": group_name, "litellm_params": litellm_params})
        else:
            resp = client.post(
                "/model/update",
                json={"model_name": group_name, "litellm_params": litellm_params, "model_info": {"id": model_id}},
            )
        resp.raise_for_status()
        return SyncResult("ok")
    except httpx.HTTPError as exc:
        return SyncResult("error", f"gateway request failed: {exc}")


def _delete_group(client: httpx.Client, group_name: str) -> SyncResult:
    try:
        model_id, db_backed = _existing_model_id(client, group_name)
        if model_id is None:
            return SyncResult("ok")  # already gone - nothing to do
        if not db_backed:
            return SyncResult("error", f"'{group_name}' is statically configured; sync will not remove it")
        resp = client.post("/model/delete", json={"id": model_id})
        resp.raise_for_status()
        return SyncResult("ok")
    except httpx.HTTPError as exc:
        return SyncResult("error", f"gateway request failed: {exc}")


def effective_declared_models(agent) -> dict[str, Any]:
    """`agent.declared_models` plus, for an external agent, each policy fallback under its implicit key
    `<key>__policy` (add-shared-control-plane D4) - exactly the key a hosted spec's inline `policy_fallback` gets, so
    the gateway group (`<slug>__<key>__policy`) and the scoped key are the same for both runtimes."""
    out = dict(getattr(agent, "declared_models", None) or {})
    if (getattr(agent, "runtime", None) or "external") != "hosted":
        for key, ref in (getattr(agent, "policy_fallbacks", None) or {}).items():
            out[f"{key}__policy"] = ref
        # add-external-agent-policy-specs (D5): the staged governance revision's differing fallbacks, each under its
        # candidate key `<key>__policy__r<n>`, so a test run under that revision can be substituted to it
        staged = getattr(agent, "staged_policy_fallbacks", None) or {}
        for key, ref in (staged.get("fallbacks") or {}).items():
            out[f"{key}__policy__r{staged.get('revision')}"] = ref
    return out


def agent_gateway_group_names(session: Session, agent: Agent) -> list[str]:
    """Every gateway model group `agent` currently has (or would have) a deployment for - primary
    plus fallback, for every declared task type that resolves to a gateway-routable provider
    (skipping `custom`-kind tasks, which have no gateway group at all). Used to scope a minted
    virtual key to exactly this set (`add-agent-playground`, design.md: "scoped to exactly that
    agent's own currently-synced model groups")."""
    slug = agent_slug(agent.name)
    names: list[str] = []
    for task_type, entry in effective_declared_models(agent).items():
        ref = declared_model_ref(entry)
        if custom_kind_endpoint(session, ref) is not None:
            continue
        names.append(model_group_name(slug, task_type))
        if declared_model_fallback_ref(entry) is not None:
            names.append(fallback_group_name(slug, task_type))
    # add-config-first-agent-harness (design.md D6): a hosted agent with a staged revision may also call that
    # revision's candidate groups (test mode), so its scoped key must allow-list them too.
    if (getattr(agent, "runtime", None) or "external") == "hosted":
        for task_type, entry in staged_candidate_models(session, agent).items():
            if custom_kind_endpoint(session, declared_model_ref(entry)) is not None:
                continue
            names.append(candidate_group_name(slug, task_type))
            if declared_model_fallback_ref(entry) is not None:
                names.append(candidate_fallback_group_name(slug, task_type))
    return names


def staged_candidate_models(session: Session, agent: Agent) -> dict[str, Any]:
    """The staged revision's model entries for slots that differ from the agent's current declared models (which
    mirror its active revision) - exactly the slots that need candidate groups. Empty when nothing is staged."""
    from app.models import AgentSpecRevision

    staged = session.scalar(
        select(AgentSpecRevision).where(AgentSpecRevision.agent_id == agent.id, AgentSpecRevision.status == "staged")
    )
    if staged is None or (staged.spec or {}).get("kind") != "AgentSpec":
        return {}  # an external agent's staged governance spec has no model slots (its fallbacks: D5)
    current = agent.declared_models or {}
    # add-tiered-model-routing (design.md D2): compared in `declared_models` shape, so each tier of a tiered slot is
    # its own `<slot>__<tier>` entry and gets its own candidate group.
    from app.harness.spec import AgentSpec

    staged_models = AgentSpec.model_validate(staged.spec).declared_models()
    return {slot: entry for slot, entry in staged_models.items() if current.get(slot) != entry}


def sync_candidate_groups(
    session: Session, agent: Agent, settings: Settings, *, previous: dict[str, Any] | None = None
) -> dict[str, dict[str, Any]]:
    """Creates/updates `<slug>__candidate__<task>` (and its fallback) for every slot in `staged_candidate_models`,
    and removes every candidate group of `previous` (the candidate map before this change) no longer needed - so
    staging, re-staging, unstaging and promotion all converge on exactly the current staged revision's changed
    slots. Same never-raises, report-every-outcome convention as `sync_agent_model_groups`."""
    if not settings.gateway_url:
        return {"*": SyncResult("skipped", "no gateway configured (EVAL_GATEWAY_URL unset)").as_dict()}
    admin_key = os.environ.get("EVAL_GATEWAY_ADMIN_KEY")
    if not admin_key:
        return {"*": SyncResult("skipped", "no gateway admin credential configured").as_dict()}
    slug = agent_slug(agent.name)
    current = staged_candidate_models(session, agent)
    previous = previous or {}
    results: dict[str, dict[str, Any]] = {}
    try:
        client = httpx.Client(
            base_url=settings.gateway_url, timeout=settings.gateway_sync_timeout_s,
            headers={"Authorization": f"Bearer {admin_key}"},
        )
    except Exception as exc:  # noqa: BLE001
        return {"*": SyncResult("error", f"could not reach gateway: {exc}").as_dict()}
    try:
        for task_type, entry in previous.items():
            keep = task_type in current
            keep_fallback = keep and declared_model_fallback_ref(current[task_type]) is not None
            if not keep:
                results[f"candidate:{task_type}"] = _delete_group(client, candidate_group_name(slug, task_type)).as_dict()
            if declared_model_fallback_ref(entry) is not None and not keep_fallback:
                results[f"candidate:{task_type}__fallback"] = _delete_group(
                    client, candidate_fallback_group_name(slug, task_type)
                ).as_dict()
        for task_type, entry in current.items():
            ref = declared_model_ref(entry)
            if custom_kind_endpoint(session, ref) is not None:
                results[f"candidate:{task_type}"] = SyncResult("not_gateway_routed").as_dict()
                continue
            params = entry.get("params") if isinstance(entry, dict) else None
            try:
                litellm_params = to_litellm_params(session, ref, params, settings)
            except ValueError as exc:
                results[f"candidate:{task_type}"] = SyncResult("error", str(exc)).as_dict()
                continue
            results[f"candidate:{task_type}"] = _upsert_group(
                client, candidate_group_name(slug, task_type), litellm_params
            ).as_dict()
            fallback_ref = declared_model_fallback_ref(entry)
            if fallback_ref is not None:
                try:
                    fb_params = to_litellm_params(session, fallback_ref, params, settings)
                except ValueError as exc:
                    results[f"candidate:{task_type}__fallback"] = SyncResult("error", str(exc)).as_dict()
                else:
                    results[f"candidate:{task_type}__fallback"] = _upsert_group(
                        client, candidate_fallback_group_name(slug, task_type), fb_params
                    ).as_dict()
    finally:
        client.close()
    return results


def delete_all_agent_groups(session: Session, agent: Agent, settings: Settings) -> dict[str, dict[str, Any]]:
    """Removes every gateway group of `agent` - its declared tasks' primary and fallback groups and every
    `<slug>__candidate__*` group - when a hosted agent is deleted (`add-config-first-agent-harness`). Never raises."""
    if not settings.gateway_url or not os.environ.get("EVAL_GATEWAY_ADMIN_KEY"):
        return {"*": SyncResult("skipped", "no gateway configured").as_dict()}
    slug = agent_slug(agent.name)
    results = sync_agent_model_groups(session, _Gone(), settings, previous_declared_models=agent.declared_models or {},
                                      slug_override=slug)
    names = list_model_group_names(settings) or []
    try:
        with httpx.Client(
            base_url=settings.gateway_url, timeout=settings.gateway_sync_timeout_s,
            headers={"Authorization": f"Bearer {os.environ['EVAL_GATEWAY_ADMIN_KEY']}"},
        ) as client:
            for name in names:
                if name.startswith(f"{slug}__candidate__"):
                    results[name] = _delete_group(client, name).as_dict()
    except Exception as exc:  # noqa: BLE001
        results["candidates"] = SyncResult("error", f"could not reach gateway: {exc}").as_dict()
    return results


class _Gone:
    """Stands in for a deleted agent in `sync_agent_model_groups`: no declared models, so every previously declared
    task's groups are removed."""

    name = ""
    declared_models: dict = {}


@dataclass(frozen=True)
class MintResult:
    status: str  # "ok" | "error" | "skipped"
    key: str | None = None
    detail: str | None = None

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"status": self.status}
        if self.detail:
            out["detail"] = self.detail
        return out


def _delete_existing_key_by_alias(gateway_url: str, admin_key: str, alias: str, timeout: float) -> None:
    """Best-effort: clears any previously-minted key under `alias` before a (re-)mint - litellm's
    `/key/generate` rejects a `key_alias` that's already in use ("Unique key aliases across all keys
    are required"), which every re-mint after the first would otherwise hit (found live: re-enabling
    playground, or a declared-model change, for an agent that already had a key minted). Swallows any
    failure (including "no such alias", which `/key/delete` itself treats as a no-op, not an error) -
    this is purely clearing the way for the generate call below, whose own result is what actually
    matters; never raises, mirroring every other call in this module."""
    try:
        httpx.post(
            f"{gateway_url.rstrip('/')}/key/delete",
            json={"key_aliases": [alias]},
            headers={"Authorization": f"Bearer {admin_key}"},
            timeout=timeout,
        )
    except httpx.HTTPError as exc:
        logger.warning("could not pre-delete gateway key alias %r before re-minting: %s", alias, exc)


def key_metadata(agent) -> dict[str, Any]:
    """What a virtual key carries so the gateway's control guard knows whose call it is (add-shared-control-plane
    D3): a hosted key is marked as already enforced by the harness."""
    return {"agent_id": agent.id, "agent_slug": agent_slug(agent.name),
            "runtime": getattr(agent, "runtime", None) or "external"}


def _update_alias(client: httpx.Client, alias: str, wanted: dict[str, Any], out: dict[str, Any]) -> dict[str, Any]:
    """Sets `wanted` on every key under `alias`, recording the outcome in `out` (returned unchanged otherwise)."""
    try:
        resp = client.get("/key/list", params={"key_alias": alias, "return_full_object": "true"})
        resp.raise_for_status()
        keys = [k for k in resp.json().get("keys", []) if isinstance(k, dict) and k.get("key_alias") == alias]
        if not keys:
            out["missing"].append(alias)
        for key in keys:
            current = key.get("metadata") or {}
            if all(current.get(k) == v for k, v in wanted.items()):
                out["unchanged"].append(alias)
                continue
            upd = client.post("/key/update", json={"key": key["token"], "metadata": {**current, **wanted}})
            upd.raise_for_status()
            out["updated"].append(alias)
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        out["errors"][alias] = str(exc)
    return {}


def update_key_metadata(session: Session, settings: Settings) -> dict[str, Any]:
    """Brings every agent's existing virtual key up to date with `key_metadata` (add-shared-control-plane task 2.4):
    finds each agent's key by its alias (`/key/list`) and sets its metadata with `/key/update` when it differs.
    Idempotent: a rerun updates nothing. Returns `{"updated": [...], "unchanged": [...], "missing": [...],
    "errors": {...}}`, or `{"skipped": reason}` without a gateway. Never raises."""
    from sqlalchemy import select

    if not settings.gateway_url:
        return {"skipped": "no gateway configured (EVAL_GATEWAY_URL unset)"}
    admin_key = os.environ.get("EVAL_GATEWAY_ADMIN_KEY")
    if not admin_key:
        return {"skipped": "no gateway admin credential configured"}
    out: dict[str, Any] = {"updated": [], "unchanged": [], "missing": [], "errors": {}}
    try:
        client = httpx.Client(base_url=settings.gateway_url, timeout=settings.gateway_sync_timeout_s,
                              headers={"Authorization": f"Bearer {admin_key}"})
    except Exception as exc:  # noqa: BLE001
        return {"skipped": f"could not reach gateway: {exc}"}
    with client:
        for agent in session.scalars(select(Agent).order_by(Agent.id)):
            alias = agent_slug(agent.name)
            if agent.control_key_enc is not None:
                _update_alias(client, f"{alias}__control", {**key_metadata(agent), "runtime": "control"}, out)
            _update_alias(client, alias, key_metadata(agent), out)
    return out


def mint_virtual_key(session: Session, agent: Agent, settings: Settings, *, control: bool = False) -> MintResult:
    """Mints a gateway virtual key scoped to `agent`'s current gateway-routable groups
    (`agent_gateway_group_names`) - the automation `gateway/README.md` previously documented as a
    manual `curl .../key/generate` an operator ran by hand (`add-agent-playground`). `"skipped"`
    (not an error) when the gateway isn't configured, mirroring `sync_agent_model_groups`'s own
    convention; never raises.

    Every call site names this "re-minting" (enable, rotate, a declared-model change), implying a
    previous key under this agent's alias is replaced - but a bare `/key/generate` doesn't replace
    anything by itself, and litellm enforces globally unique `key_alias` values, so the *second* call
    for the same agent name always failed with a 400 until this pre-delete was added."""
    if not settings.gateway_url:
        return MintResult("skipped", detail="no gateway configured (EVAL_GATEWAY_URL unset)")
    admin_key = os.environ.get("EVAL_GATEWAY_ADMIN_KEY")
    if not admin_key:
        return MintResult("skipped", detail="no gateway admin credential configured")

    # add-shared-control-plane D8: a router's platform-held control key - its own alias, and marked `control` so the
    # gateway guard knows its calls were decided in-process by the platform (they never leave the backend).
    alias = f"{agent_slug(agent.name)}__control" if control else agent_slug(agent.name)
    _delete_existing_key_by_alias(settings.gateway_url, admin_key, alias, settings.gateway_sync_timeout_s)

    groups = agent_gateway_group_names(session, agent)
    metadata = {**key_metadata(agent), "runtime": "control"} if control else key_metadata(agent)
    try:
        resp = httpx.post(
            f"{settings.gateway_url.rstrip('/')}/key/generate",
            json={"models": groups, "key_alias": alias, "metadata": metadata},
            headers={"Authorization": f"Bearer {admin_key}"},
            timeout=settings.gateway_sync_timeout_s,
        )
        resp.raise_for_status()
        key = resp.json().get("key")
        if not key:
            return MintResult("error", detail="gateway response had no 'key' field")
        return MintResult("ok", key=key)
    except httpx.HTTPError as exc:
        return MintResult("error", detail=f"gateway request failed: {exc}")


def sync_agent_model_groups(
    session: Session,
    agent: Agent,
    settings: Settings,
    *,
    previous_declared_models: dict[str, Any] | None = None,
    slug_override: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Creates/updates the gateway's `<agent-slug>__<task-type>` model group for every entry in
    `agent.declared_models`, and removes the group for any task type present in
    `previous_declared_models` (an update's pre-change map) but no longer declared. When a
    declared model carries a `fallback` reference (`add-declared-model-fallback`), its own
    `<agent-slug>__<task-type>__fallback` group is kept in sync the same way, reported under the
    key `"<task_type>__fallback"` - created/updated while the fallback is set, removed if the
    fallback is cleared (task type still declared) or the task type itself is removed. A fallback
    reference that fails to resolve (e.g. its provider was since removed) reports an error under
    that key without touching any already-existing fallback group - mirroring exactly how a
    broken *primary* reference is handled below, rather than introducing different behavior for
    the fallback case. Returns one `SyncResult` (as a plain dict, ready to put straight in an API
    response) per affected task type (and, where relevant, per `<task_type>__fallback`);
    `{"*": ...}` when sync could not even be attempted. Never raises."""
    if not settings.gateway_url:
        return {"*": SyncResult("skipped", "no gateway configured (EVAL_GATEWAY_URL unset)").as_dict()}
    admin_key = os.environ.get("EVAL_GATEWAY_ADMIN_KEY")
    if not admin_key:
        return {"*": SyncResult("skipped", "no gateway admin credential configured").as_dict()}

    slug = slug_override or agent_slug(agent.name)
    results: dict[str, dict[str, Any]] = {}
    try:
        client = httpx.Client(
            base_url=settings.gateway_url,
            timeout=settings.gateway_sync_timeout_s,
            headers={"Authorization": f"Bearer {admin_key}"},
        )
    except Exception as exc:  # noqa: BLE001 - a malformed gateway_url must not crash the caller
        return {"*": SyncResult("error", f"could not reach gateway: {exc}").as_dict()}

    try:
        current = effective_declared_models(agent)
        previous = previous_declared_models or {}
        removed_task_types = set(previous) - set(current)
        for task_type in removed_task_types:
            results[task_type] = _delete_group(client, model_group_name(slug, task_type)).as_dict()
            prev_entry = previous.get(task_type)
            if prev_entry is not None and declared_model_fallback_ref(prev_entry) is not None:
                fb_key = f"{task_type}__fallback"
                results[fb_key] = _delete_group(client, fallback_group_name(slug, task_type)).as_dict()

        for task_type, entry in current.items():
            ref = declared_model_ref(entry)
            params = entry.get("params") if isinstance(entry, dict) else None

            if custom_kind_endpoint(session, ref) is not None:
                # Never gateway-routed - an explicit status, not an error (add-custom-model-provider-kind). Any
                # fallback this task type declares doesn't apply either: there is no primary group to fall back
                # from. Clean up whatever gateway groups this task type may have had from a prior,
                # gateway-routable declared model - `_delete_group` is a no-op if there's nothing to remove.
                _delete_group(client, model_group_name(slug, task_type))
                _delete_group(client, fallback_group_name(slug, task_type))
                results[task_type] = SyncResult(
                    "not_gateway_routed", "custom-kind model; not routed through the gateway"
                ).as_dict()
                continue

            try:
                litellm_params = to_litellm_params(session, ref, params, settings)
            except ValueError as exc:
                results[task_type] = SyncResult("error", str(exc)).as_dict()
                continue
            results[task_type] = _upsert_group(client, model_group_name(slug, task_type), litellm_params).as_dict()

            fallback_ref = declared_model_fallback_ref(entry)
            prev_entry = previous.get(task_type)
            prev_fallback_ref = declared_model_fallback_ref(prev_entry) if prev_entry is not None else None
            fb_key = f"{task_type}__fallback"
            if fallback_ref is not None:
                try:
                    fallback_params = to_litellm_params(session, fallback_ref, params, settings)
                except ValueError as exc:
                    results[fb_key] = SyncResult("error", str(exc)).as_dict()
                else:
                    results[fb_key] = _upsert_group(
                        client, fallback_group_name(slug, task_type), fallback_params
                    ).as_dict()
            elif prev_fallback_ref is not None:
                # the fallback was cleared but the task type is still declared - remove its now-orphaned
                # gateway group rather than leaving it configured but unreferenced by anything
                results[fb_key] = _delete_group(client, fallback_group_name(slug, task_type)).as_dict()
    finally:
        client.close()
    return results


def list_model_group_names(settings: Settings) -> list[str] | None:
    """Every model group name the gateway currently has (static or db-backed), or `None` when the gateway is not
    configured or cannot be read - used by the harness compliance report to find orphaned candidate groups
    (`add-config-first-agent-harness`). Never raises."""
    if not settings.gateway_url:
        return None
    admin_key = os.environ.get("EVAL_GATEWAY_ADMIN_KEY")
    if not admin_key:
        return None
    try:
        with httpx.Client(
            base_url=settings.gateway_url,
            timeout=settings.gateway_sync_timeout_s,
            headers={"Authorization": f"Bearer {admin_key}"},
        ) as client:
            resp = client.get("/model/info")
            resp.raise_for_status()
            return sorted({e.get("model_name") for e in resp.json().get("data", []) if e.get("model_name")})
    except Exception:  # noqa: BLE001 - a report, never a failure
        return None


# ---------------------------------------------------------------- the platform's evaluator (route-live-evaluation-
# through-gateway, design.md D2): one gateway group per evaluator model reference, `eval__<readable slug>-<hash>`.
EVALUATOR_GROUP_PREFIX = "eval__"
EVALUATOR_GROUP_TTL_S = 600.0
_evaluator_groups: dict[tuple[str, str], tuple[dict[str, Any], float]] = {}  # (gateway, group) -> (params, at)


def evaluator_group_name(ref: str) -> str:
    """The evaluator group for model reference `ref`: a readable slug plus a short hash of the exact reference, so two
    references that fold to the same slug ("a:b" and "a.b") never share a group."""
    import hashlib

    slug = _SLUG_RE.sub("-", ref.lower().lstrip("@")).strip("-") or "model"
    return f"{EVALUATOR_GROUP_PREFIX}{slug}-{hashlib.sha1(ref.encode()).hexdigest()[:4]}"


def _admin_client(settings: Settings) -> httpx.Client | None:
    admin_key = os.environ.get("EVAL_GATEWAY_ADMIN_KEY")
    if not settings.gateway_url or not admin_key:
        return None
    return httpx.Client(base_url=settings.gateway_url, timeout=settings.gateway_sync_timeout_s,
                        headers={"Authorization": f"Bearer {admin_key}"})


def ensure_evaluator_group(session: Session, ref: str, settings: Settings) -> tuple[str, SyncResult]:
    """Makes sure the gateway has `ref`'s evaluator group, routed exactly as an agent's group for the same reference
    (`to_litellm_params`). Idempotent, and remembered per process for `EVALUATOR_GROUP_TTL_S`, so a tick costs one
    gateway call per evaluator model at most. Returns `(group name, result)`; never raises."""
    import time

    group = evaluator_group_name(ref)
    try:
        params = to_litellm_params(session, ref, None, settings)
    except ValueError as exc:
        return group, SyncResult("error", str(exc))
    cache_key = (settings.gateway_url or "", group)
    hit = _evaluator_groups.get(cache_key)
    if hit and hit[0] == params and time.monotonic() - hit[1] < EVALUATOR_GROUP_TTL_S:
        return group, SyncResult("ok")
    client = _admin_client(settings)
    if client is None:
        return group, SyncResult("skipped", "no gateway or gateway admin credential configured")
    with client:
        result = _upsert_group(client, group, params)
    if result.status == "ok":
        _evaluator_groups[cache_key] = (params, time.monotonic())
    return group, result


def forget_evaluator_groups() -> None:
    """Clears the per-process cache (tests, or after a gateway reset)."""
    _evaluator_groups.clear()


# ---------------------------------------------------------------- the platform evaluator key (D3)
EVALUATOR_KEY_ALIAS = "platform-evaluator"
EVALUATOR_KEY_METADATA = {"runtime": "evaluation", "owner": "platform"}


def evaluator_group_names_in_gateway(client: httpx.Client) -> list[str]:
    resp = client.get("/model/info")
    resp.raise_for_status()
    return sorted({e.get("model_name") for e in resp.json().get("data", [])
                   if str(e.get("model_name") or "").startswith(EVALUATOR_GROUP_PREFIX)})


def mint_evaluator_key(settings: Settings, groups: list[str]) -> MintResult:
    """Mints the platform evaluator key, scoped to `groups` (the evaluator groups) and marked `runtime: evaluation`,
    replacing any previous key under its alias. Never raises."""
    admin_key = os.environ.get("EVAL_GATEWAY_ADMIN_KEY")
    if not settings.gateway_url or not admin_key:
        return MintResult("skipped", detail="no gateway or gateway admin credential configured")
    _delete_existing_key_by_alias(settings.gateway_url, admin_key, EVALUATOR_KEY_ALIAS, settings.gateway_sync_timeout_s)
    try:
        resp = httpx.post(f"{settings.gateway_url.rstrip('/')}/key/generate",
                          json={"models": sorted(groups), "key_alias": EVALUATOR_KEY_ALIAS,
                                "metadata": dict(EVALUATOR_KEY_METADATA)},
                          headers={"Authorization": f"Bearer {admin_key}"}, timeout=settings.gateway_sync_timeout_s)
        resp.raise_for_status()
        key = resp.json().get("key")
        return MintResult("ok", key=key) if key else MintResult("error", detail="gateway response had no 'key' field")
    except httpx.HTTPError as exc:
        return MintResult("error", detail=f"gateway request failed: {exc}")


def scope_evaluator_key(settings: Settings, groups: list[str]) -> SyncResult:
    """Sets the evaluator key's allowed models to exactly `groups` (`/key/update`), so it can reach only evaluator
    groups - including one just created. Never raises."""
    client = _admin_client(settings)
    if client is None:
        return SyncResult("skipped", "no gateway or gateway admin credential configured")
    try:
        with client:
            resp = client.get("/key/list", params={"key_alias": EVALUATOR_KEY_ALIAS, "return_full_object": "true"})
            resp.raise_for_status()
            keys = [k for k in resp.json().get("keys", [])
                    if isinstance(k, dict) and k.get("key_alias") == EVALUATOR_KEY_ALIAS]
            if not keys:
                return SyncResult("error", f"no gateway key with alias '{EVALUATOR_KEY_ALIAS}'")
            for k in keys:
                if sorted(k.get("models") or []) != sorted(groups):
                    upd = client.post("/key/update", json={"key": k["token"], "models": sorted(groups)})
                    upd.raise_for_status()
        return SyncResult("ok")
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        return SyncResult("error", f"gateway request failed: {exc}")
