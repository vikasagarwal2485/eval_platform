"""The platform evaluator's gateway access (route-live-evaluation-through-gateway, design.md D2, D3).

The live evaluation worker judges through the shared gateway with one platform-held key, `platform-evaluator`:
- marked `runtime: evaluation`, which the control guard does not decide again, because the worker already applied
  the turn's classification to its choice of evaluators;
- scoped to the evaluator groups (`eval__...`) only;
- stored encrypted with EVAL_SECRET_KEY in `platform_credential`, and never returned by any API.

`prepare(session, settings, ref)` makes a judge call possible for evaluator model `ref`: it ensures the model's group,
the key, and the key's scope, then returns `(group, key)`. It raises `EvaluatorUnavailable` with the reason when the
platform cannot judge through the gateway; the worker then skips with `gateway_not_configured`.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import gateway_sync as gs
from app.core.secrets import PlaygroundSecretsDisabled, decrypt, encrypt
from app.models import PlatformCredential, utcnow

CREDENTIAL = gs.EVALUATOR_KEY_ALIAS
_scoped: set[str] = set()  # evaluator groups the stored key is known to reach (per process)


class EvaluatorUnavailable(RuntimeError):
    """The platform cannot judge through the gateway; `str(exc)` says why."""


def _require_config(settings) -> None:
    import os

    missing = [name for name, ok in (("EVAL_GATEWAY_URL", settings.gateway_url),
                                     ("EVAL_GATEWAY_ADMIN_KEY", os.environ.get("EVAL_GATEWAY_ADMIN_KEY")),
                                     ("EVAL_SECRET_KEY", settings.playground_secret_key)) if not ok]
    if missing:
        raise EvaluatorUnavailable(f"live evaluation judges only through the gateway; {', '.join(missing)} "
                                   f"{'is' if len(missing) == 1 else 'are'} not set")


def _row(session: Session) -> PlatformCredential | None:
    return session.scalar(select(PlatformCredential).where(PlatformCredential.name == CREDENTIAL))


def _store(session: Session, key: str, settings, *, rotated: bool) -> None:
    row = _row(session)
    ciphertext = encrypt(key, secret_key=settings.playground_secret_key)
    if row is None:
        session.add(PlatformCredential(name=CREDENTIAL, key_enc=ciphertext, created_at=utcnow()))
    else:
        row.key_enc = ciphertext
        if rotated:
            row.rotated_at = utcnow()
    session.flush()


def _mint(session: Session, settings, groups: list[str], *, rotated: bool) -> str:
    result = gs.mint_evaluator_key(settings, groups)
    if result.status != "ok" or not result.key:
        raise EvaluatorUnavailable(f"could not mint the '{CREDENTIAL}' gateway key: {result.detail}")
    _store(session, result.key, settings, rotated=rotated)
    _scoped.clear()
    _scoped.update(groups)
    return result.key


def _current_groups(settings) -> list[str]:
    client = gs._admin_client(settings)
    if client is None:
        return []
    with client:
        return gs.evaluator_group_names_in_gateway(client)


def prepare(session: Session, settings, ref: str) -> tuple[str, str]:
    """`(group, key)` for judging with evaluator model `ref` through the gateway. Raises `EvaluatorUnavailable`."""
    _require_config(settings)
    group, result = gs.ensure_evaluator_group(session, ref, settings)
    if result.status != "ok":
        raise EvaluatorUnavailable(f"could not create the evaluator group '{group}' for {ref}: {result.detail}")
    row = _row(session)
    if row is None:
        key = _mint(session, settings, sorted({*_current_groups(settings), group}), rotated=False)
        return group, key
    try:
        key = decrypt(row.key_enc, secret_key=settings.playground_secret_key)
    except (PlaygroundSecretsDisabled, ValueError):
        # stored under a different EVAL_SECRET_KEY: replace it rather than fail every evaluation
        return group, _mint(session, settings, sorted({*_current_groups(settings), group}), rotated=True)
    if group not in _scoped:
        groups = sorted({*_current_groups(settings), group})
        scoped = gs.scope_evaluator_key(settings, groups)
        if scoped.status != "ok":
            raise EvaluatorUnavailable(f"could not scope the '{CREDENTIAL}' key to {group}: {scoped.detail}")
        _scoped.update(groups)
    return group, key


def rotate(session: Session, settings, *, actor: str | None) -> dict:
    """Mints a new evaluator key (the old one stops working), stores it and audits the rotation. Never returns the
    key."""
    from app.harness import audit

    _require_config(settings)
    groups = _current_groups(settings)
    _mint(session, settings, groups, rotated=True)
    audit.record(session, actor=actor, action="platform.evaluator_key.rotate", target_type="platform_credential",
                 target_id=_row(session).id, details={"alias": CREDENTIAL, "groups": groups})
    session.flush()
    return {"status": "ok", "alias": CREDENTIAL, "groups": groups}


def forget() -> None:
    """Clears the per-process scope cache (tests)."""
    _scoped.clear()
    gs.forget_evaluator_groups()
