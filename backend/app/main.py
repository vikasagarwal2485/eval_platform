"""FastAPI application factory."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

import app.models  # noqa: F401  (register tables)
from app import repo
from app.api import (
    agents,
    control,
    export,
    harness,
    harness_batches,
    harness_catalog,
    harness_improvement,
    harness_tiering,
    health,
    ingest,
    providers,
    runs,
    skills,
    suites,
    traces,
)
from app.config import Settings, load_settings
from app.core.eval_worker import EvaluationWorker
from app.core.events import EventHub, agent_channel
from app.core.model_discovery import ModelDiscovery
from app.core.runner import Runner
from app.core.suite_io import seed_starter_suite
from app.core.tracing import setup_tracing
from app.db import make_engine, make_session_factory
from app.harness.catalog.store import ensure_catalog_seeded
from app.harness.org_policy import ensure_seeded as ensure_org_baseline
from app.harness.runtime import HarnessRuntime
from app.harness.suite_batch import mark_interrupted as mark_batches_interrupted
from app.migrate import upgrade_to_head
from app.ollama.client import HttpOllamaClient, OllamaClient
from app.providers.backend import ModelRouter
from app.providers.factories import make_factories
from app.tempo.client import TempoClient


def create_app(
    settings: Settings | None = None,
    ollama: OllamaClient | None = None,
    session_factory=None,
    provider_transport=None,
    tempo_transport=None,
    harness_gateway_transport=None,
    harness_classifier_transport=None,
    eval_gateway_transport=None,
) -> FastAPI:
    settings = settings or load_settings()
    setup_tracing(settings)  # add-otel-tracing: a graceful no-op when settings.otel_endpoint is unset

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.harness.bind_loop(asyncio.get_running_loop())
        # add-pii-entity-detection (design.md D5): the name/address model is loaded before serving, so no request's
        # classification waits for it (loaded once per process; unavailable is reported, never fatal)
        from app.harness.policies import entities

        await asyncio.to_thread(entities.warm)
        # add-external-test-run-ledger (D3): a Test console run left `running` by a restart is closed as abandoned
        from app.core.test_runs import sweep_abandoned

        with app.state.session_factory() as session:
            sweep_abandoned(session)
            session.commit()
        await app.state.runner.start()
        await app.state.eval_worker.start()
        await app.state.improvement_worker.start()
        yield
        await app.state.harness.aclose()
        await app.state.eval_worker.stop()
        await app.state.improvement_worker.stop()
        await app.state.runner.stop()
        await app.state.router.aclose()  # closes enterprise backends and the Ollama client
        if app.state.tempo is not None:
            await app.state.tempo.aclose()

    app = FastAPI(title="Model Eval Platform", lifespan=lifespan)
    app.state.settings = settings
    app.state.ollama = ollama or HttpOllamaClient(settings.ollama_base_url, settings.request_timeout_s)
    app.state.discovery = ModelDiscovery(app.state.ollama)
    if session_factory is None:
        upgrade_to_head(settings.db_url)
        engine = make_engine(settings.db_url)
        session_factory = make_session_factory(engine)
    app.state.session_factory = session_factory

    app.state.hub = EventHub()
    # Stored directly too (not just folded into the backend factories) so a `custom`-kind provider's health
    # check (`add-custom-model-provider-kind`) - a plain HTTP call with no `ModelBackend` of its own - can be
    # tested against the same injected transport every other provider kind's calls already use.
    app.state.provider_transport = provider_transport
    app.state.router = ModelRouter(
        app.state.ollama, session_factory, factories=make_factories(settings, provider_transport)
    )
    app.state.runner = Runner(session_factory, app.state.router, app.state.discovery, app.state.hub, settings)
    # add-otel-tracing: None (unset tempo_base_url) is a supported, graceful "not configured" state -
    # the /api/traces/{trace_id} endpoint reports it clearly rather than every call site checking it.
    app.state.tempo = (
        TempoClient(settings.tempo_base_url, transport=tempo_transport) if settings.tempo_base_url else None
    )

    async def _publish_eval_event(agent_id: int, type_: str, data: dict) -> None:
        app.state.hub.publish(agent_channel(agent_id), type_, data)

    from app.harness.improvement.worker import ImprovementWorker

    # add-classifier-improvement-loop (design.md D3): the labeller is asked through the gateway like a judge
    _redactor = getattr(app.state.router, "redactor", None)
    app.state.improvement_worker = ImprovementWorker(
        session_factory, settings=settings, tick_interval_s=settings.improvement_tick_s,
        gateway_transport=eval_gateway_transport, redact=_redactor.redact if _redactor is not None else None)
    app.state.eval_worker = EvaluationWorker(
        session_factory,
        app.state.router,
        app.state.discovery,
        is_measuring=app.state.runner.is_measuring,
        on_event=_publish_eval_event,
        # route-live-evaluation-through-gateway: judge calls go through the gateway only (a test seam, like the
        # hosted runtime's `harness_gateway_transport`)
        settings=settings,
        gateway_transport=eval_gateway_transport,
    )

    # add-config-first-agent-harness: the hosted runtime (design.md D1) - in-process, behind `invoke()`. The two
    # transports are test seams for the gateway and the custom-kind classifier, exactly like `provider_transport`.
    app.state.harness = HarnessRuntime(
        session_factory,
        app.state.hub,
        settings,
        gateway_transport=harness_gateway_transport,
        classifier_transport=harness_classifier_transport,
        is_measuring=app.state.runner.is_measuring,
    )

    with session_factory() as session:
        seed_starter_suite(session)
        mark_batches_interrupted(session)  # a suite batch still running when the server last stopped
        ensure_org_baseline(session)  # first start: version 1 of the org baseline, from harness/org-baseline.yaml
        ensure_catalog_seeded(session)  # first start: version 1 of the `tasks` catalog, from harness/catalog/tasks.yaml
        session.commit()

    @app.exception_handler(repo.NotFound)
    async def _not_found(_: Request, exc: repo.NotFound):
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(repo.Conflict)
    async def _conflict(_: Request, exc: repo.Conflict):
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    app.include_router(health.router)
    app.include_router(suites.router)
    app.include_router(skills.router)
    app.include_router(providers.router)
    app.include_router(export.router)  # before runs: /runs/compare must not match /runs/{id}
    app.include_router(runs.router)
    app.include_router(ingest.router)
    app.include_router(agents.router)
    app.include_router(harness.router)
    app.include_router(harness_tiering.router)
    app.include_router(harness_improvement.router)
    app.include_router(harness_batches.router)
    app.include_router(harness_catalog.router)
    app.include_router(traces.router)
    control.install(app)  # add-shared-control-plane
    _mount_frontend(app, settings)
    return app


def _mount_frontend(app: FastAPI, settings: Settings) -> None:
    """Serve the built SPA (if present) so one process/URL serves both UI and API."""
    dist = settings.frontend_dist.resolve()
    if not (dist / "index.html").exists():
        return
    if (dist / "assets").exists():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str):
        if path == "api" or path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not found")
        candidate = (dist / path).resolve()
        # index.html names the hashed bundle of the current build: make the browser revalidate it,
        # or after a rebuild it keeps loading the previous bundle (the hashed assets can cache freely).
        index = dist / "index.html"
        if path and candidate.is_file() and dist in candidate.parents and candidate != index:  # never serve outside dist/
            return FileResponse(candidate)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})  # also client-side routes


def app_factory() -> FastAPI:  # uvicorn --factory app.main:app_factory
    return create_app()
