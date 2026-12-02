"""Connectors: platform-registered MCP tool servers (spec `agent-harness-connectors`, design.md D8).

Two halves:

- **Registry** (`ConnectorIn`, `create` / `update` / `delete` / `get_by_name` / ...): a connector is a unique name, a
  transport (`mcp_stdio`: command, args, cwd and an interpreter choice; `mcp_http`: a URL), a tool allowlist,
  credentials given only as `${ENV_VAR}` references to the platform's own environment, a timeout and an enabled flag.
  Every change is audited; a connector named by an active or staged revision cannot be deleted.
- **Client** (`call_tool`, `list_tools`): the runtime's only way to reach a tool. Each call starts the connector
  lazily (an `mcp_stdio` connector is a separate process with a scrubbed environment: PATH plus its resolved
  credential references), bounds it with the connector's timeout, and turns any failure - including the process
  crashing - into a `ConnectorError` for that one call. A crashed connector is simply started afresh next time.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import ROOT_DIR
from app.harness import audit
from app.models import AgentSpecRevision, HarnessConnector, utcnow

_ENV_REF = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class ConnectorError(RuntimeError):
    """A tool call that could not be completed (disabled, not allowed, timed out, crashed, tool error)."""


class ConnectorConflict(ValueError):
    pass


# ------------------------------------------------------------------ registry
class StdioConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # `agents_venv`: the reference agents' interpreter, resolved exactly like the playground resolves it, so a
    # connector such as an `agents/` script runs with its own dependencies; `backend`: this process's interpreter.
    # With an interpreter, `args` follow it (e.g. ["-m", "harness.connectors.routing_mcp.server"]); without one,
    # `command` is required.
    interpreter: Literal["agents_venv", "backend"] | None = None
    command: str | None = None
    args: list[str] = []
    cwd: str = Field(default=".", description="Working directory, relative to the repository root.")


class HttpConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(pattern=r"^https?://")


class ConnectorIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,99}$")
    transport: Literal["mcp_stdio", "mcp_http"]
    stdio: StdioConfig | None = None
    http: HttpConfig | None = None
    tools: list[str] = Field(min_length=1, description="The tool allowlist.")
    # Environment variable inside the connector (or HTTP header, for mcp_http) -> `${PLATFORM_ENV_VAR}`.
    credential_env: dict[str, str] = {}
    timeout_s: float = Field(default=30.0, gt=0, le=600)
    enabled: bool = True

    @field_validator("credential_env")
    @classmethod
    def _only_references(cls, v: dict[str, str]) -> dict[str, str]:
        for key, value in v.items():
            if not _ENV_NAME.match(key) and not re.match(r"^[A-Za-z0-9-]+$", key):
                raise ValueError(f"credential_env key {key!r} is not a valid variable or header name")
            if not isinstance(value, str) or not _ENV_REF.match(value):
                raise ValueError(
                    f"credential_env[{key!r}] must be an environment reference like '${{MY_TOKEN}}'; "
                    "literal secret values are never accepted"
                )
        return v

    @model_validator(mode="after")
    def _transport_config(self) -> ConnectorIn:
        if self.transport == "mcp_stdio":
            if self.stdio is None:
                raise ValueError("an mcp_stdio connector needs a `stdio` section")
            if self.stdio.interpreter is None and not self.stdio.command:
                raise ValueError("an mcp_stdio connector needs either an interpreter or a command")
            if self.http is not None:
                raise ValueError("an mcp_stdio connector takes no `http` section")
        else:
            if self.http is None:
                raise ValueError("an mcp_http connector needs an `http` section")
            if self.stdio is not None:
                raise ValueError("an mcp_http connector takes no `stdio` section")
        return self

    def config(self) -> dict:
        return (self.stdio or self.http).model_dump()  # type: ignore[union-attr]


def get_by_name(session: Session, name: str) -> HarnessConnector | None:
    return session.scalar(select(HarnessConnector).where(HarnessConnector.name == name))


def get_or_404(session: Session, name: str) -> HarnessConnector:
    from app.repo import NotFound

    row = get_by_name(session, name)
    if row is None:
        raise NotFound(f"connector '{name}' not found")
    return row


def list_all(session: Session) -> list[HarnessConnector]:
    return list(session.scalars(select(HarnessConnector).order_by(HarnessConnector.name)))


def users_of(session: Session, name: str) -> list[str]:
    """Names of the agents whose active or staged revision names connector `name`."""
    from app.models import Agent

    out: set[str] = set()
    rows = session.execute(
        select(Agent.name, AgentSpecRevision.spec)
        .join(AgentSpecRevision, AgentSpecRevision.agent_id == Agent.id)
        .where(AgentSpecRevision.status.in_(("active", "staged")))
    )
    for agent_name, spec in rows:
        if any(c.get("name") == name for c in (spec or {}).get("connectors", [])):
            out.add(agent_name)
    return sorted(out)


def create(session: Session, data: ConnectorIn, *, actor: str) -> HarnessConnector:
    if get_by_name(session, data.name) is not None:
        from app.repo import Conflict

        raise Conflict(f"a connector named '{data.name}' already exists")
    row = HarnessConnector(
        name=data.name,
        transport=data.transport,
        config=data.config(),
        tools=list(data.tools),
        credential_env=dict(data.credential_env),
        timeout_s=data.timeout_s,
        enabled=data.enabled,
    )
    session.add(row)
    session.flush()
    audit.record(session, actor=actor, action="connector.create", target_type="connector", target_id=row.name,
                 details=_audit_details(row))
    return row


def update(session: Session, name: str, data: ConnectorIn, *, actor: str) -> HarnessConnector:
    row = get_or_404(session, name)
    if data.name != name:
        raise ConnectorConflict("a connector cannot be renamed; register a new one instead")
    was_enabled = row.enabled
    row.transport = data.transport
    row.config = data.config()
    row.tools = list(data.tools)
    row.credential_env = dict(data.credential_env)
    row.timeout_s = data.timeout_s
    row.enabled = data.enabled
    row.updated_at = utcnow()
    session.flush()
    action = "connector.update"
    if was_enabled and not row.enabled:
        action = "connector.disable"
    elif not was_enabled and row.enabled:
        action = "connector.enable"
    audit.record(session, actor=actor, action=action, target_type="connector", target_id=row.name,
                 details=_audit_details(row))
    return row


def set_enabled(session: Session, name: str, enabled: bool, *, actor: str) -> HarnessConnector:
    row = get_or_404(session, name)
    if row.enabled != enabled:
        row.enabled = enabled
        row.updated_at = utcnow()
        session.flush()
        audit.record(session, actor=actor, action="connector.enable" if enabled else "connector.disable",
                     target_type="connector", target_id=row.name, details={})
    return row


def delete(session: Session, name: str, *, actor: str) -> None:
    row = get_or_404(session, name)
    users = users_of(session, name)
    if users:
        raise ConnectorConflict(f"connector '{name}' is used by the active or staged revision of: {', '.join(users)}")
    session.delete(row)
    session.flush()
    audit.record(session, actor=actor, action="connector.delete", target_type="connector", target_id=name, details={})


def _audit_details(row: HarnessConnector) -> dict:
    return {
        "transport": row.transport,
        "tools": row.tools,
        "credential_env": row.credential_env,
        "timeout_s": row.timeout_s,
        "enabled": row.enabled,
    }


def connector_out(row: HarnessConnector) -> dict:
    """API shape. `credential_env` carries reference *names* only (never resolved values)."""
    return {
        "id": row.id,
        "name": row.name,
        "transport": row.transport,
        "stdio" if row.transport == "mcp_stdio" else "http": row.config,
        "tools": row.tools,
        "credential_env": row.credential_env,
        "timeout_s": row.timeout_s,
        "enabled": row.enabled,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


# ------------------------------------------------------------------ client
@dataclass(frozen=True)
class ConnectorTarget:
    """A connector definition detached from the DB session, safe to use from any task."""

    name: str
    transport: str
    config: dict
    tools: tuple[str, ...]
    credential_env: dict
    timeout_s: float
    enabled: bool

    @classmethod
    def from_row(cls, row: HarnessConnector) -> ConnectorTarget:
        return cls(row.name, row.transport, dict(row.config or {}), tuple(row.tools or ()),
                   dict(row.credential_env or {}), float(row.timeout_s), bool(row.enabled))


def resolve_interpreter(choice: str | None) -> str:
    """`agents_venv` resolves exactly like `playground_spawn._resolve_interpreter` (the agents' own venv when it
    exists, else this interpreter); `backend` is this process's interpreter."""
    if choice == "agents_venv":
        from app.core.playground_spawn import SpawnError, _resolve_interpreter

        try:
            return _resolve_interpreter(ROOT_DIR / "agents")
        except SpawnError as exc:
            raise ConnectorError(str(exc)) from None
    return sys.executable


def _resolved_credentials(target: ConnectorTarget) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, ref in target.credential_env.items():
        m = _ENV_REF.match(ref)
        if m is None:
            raise ConnectorError(f"connector '{target.name}' has a malformed credential reference for {key}")
        value = os.environ.get(m.group(1))
        if value is None:
            raise ConnectorError(f"connector '{target.name}': environment variable {m.group(1)} is not set")
        out[key] = value
    return out


def stdio_params(target: ConnectorTarget):
    from mcp import StdioServerParameters

    cfg = target.config
    command = cfg.get("command") or resolve_interpreter(cfg.get("interpreter"))
    if cfg.get("interpreter") and cfg.get("command"):
        command = cfg["command"]
    cwd = (ROOT_DIR / cfg.get("cwd", ".")).resolve()
    # A scrubbed environment: PATH (so the interpreter can find its own tools) plus the resolved credential
    # references - nothing else of the platform's environment (its own secrets included) leaks into the process.
    env = {"PATH": os.environ.get("PATH", "")}
    env.update(_resolved_credentials(target))
    return StdioServerParameters(command=command, args=list(cfg.get("args") or []), cwd=str(cwd), env=env)


def _result_text(result) -> str:
    parts = []
    for c in getattr(result, "content", None) or []:
        text = getattr(c, "text", None)
        if text is not None:
            parts.append(text)
    if not parts and getattr(result, "structuredContent", None) is not None:
        return json.dumps(result.structuredContent)
    return "".join(parts)


async def _with_session(target: ConnectorTarget, fn):
    from mcp import ClientSession

    if target.transport == "mcp_stdio":
        from mcp.client.stdio import stdio_client

        async with stdio_client(stdio_params(target)) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                return await fn(session)
    from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

    headers = _resolved_credentials(target)
    async with create_mcp_http_client(headers=headers or None) as http_client:
        async with streamable_http_client(target.config["url"], http_client=http_client) as streams:
            read, write = streams[0], streams[1]
            async with ClientSession(read, write) as session:
                await session.initialize()
                return await fn(session)


async def call_tool(target: ConnectorTarget, tool: str, arguments: dict[str, Any]) -> str:
    """Calls one tool and returns its text result. The tool must be on the connector's allowlist (the runtime has
    already checked the spec's own list and the org baseline). Raises `ConnectorError` for anything that goes
    wrong - never lets a connector failure escape as anything else."""
    if not target.enabled:
        raise ConnectorError(f"connector '{target.name}' is disabled")
    if tool not in target.tools:
        raise ConnectorError(f"tool '{tool}' is not on connector '{target.name}'s allowlist")

    async def _call(session):
        result = await session.call_tool(tool, arguments)
        text = _result_text(result)
        if getattr(result, "isError", False):
            raise ConnectorError(f"tool '{tool}' failed: {text or 'error'}")
        return text

    try:
        return await asyncio.wait_for(_with_session(target, _call), timeout=target.timeout_s)
    except ConnectorError:
        raise
    except TimeoutError:
        raise ConnectorError(f"tool '{tool}' on connector '{target.name}' timed out after {target.timeout_s:g}s") from None
    except Exception as exc:  # noqa: BLE001 - a crashed/unreachable connector fails this one call only
        detail = _flatten_exception(exc)
        raise ConnectorError(f"connector '{target.name}' failed during '{tool}': {detail}") from None


async def list_tools(target: ConnectorTarget) -> list[dict]:
    """The tools the connector actually exposes (by asking it), each marked with whether it is allowlisted."""

    async def _list(session):
        result = await session.list_tools()
        return [
            {"name": t.name, "description": t.description or "", "allowed": t.name in target.tools,
             "input_schema": getattr(t, "input_schema", None) or getattr(t, "inputSchema", None)
             or {"type": "object", "properties": {}}}
            for t in result.tools
        ]

    try:
        return await asyncio.wait_for(_with_session(target, _list), timeout=target.timeout_s)
    except TimeoutError:
        raise ConnectorError(f"connector '{target.name}' timed out listing its tools") from None
    except ConnectorError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ConnectorError(f"connector '{target.name}' could not list its tools: {_flatten_exception(exc)}") from None


def _flatten_exception(exc: BaseException) -> str:
    """anyio task groups wrap the real failure in an ExceptionGroup; surface the innermost message."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return str(exc) or type(exc).__name__


def repo_root() -> Path:
    return ROOT_DIR
