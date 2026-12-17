import pytest

import app.models  # noqa: F401
from app.config import Settings
from app.db import Base, make_engine, make_session_factory

pytest_plugins = ["tests.eval_gateway"]  # the `eval_gateway` fixture (route-live-evaluation)


@pytest.fixture
def engine():
    eng = make_engine("sqlite://")
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def session_factory(engine):
    return make_session_factory(engine)


@pytest.fixture
def session(session_factory):
    s = session_factory()
    yield s
    s.close()


@pytest.fixture
def settings():
    return Settings(
        ollama_base_url="http://fake-ollama:11434",
        request_timeout_s=5.0,
        max_retries=1,
        retry_backoff_s=0.0,
        provider_max_retries=1,
        provider_backoff_s=0.0,
    )


@pytest.fixture
def file_session_factory(tmp_path):
    """File-backed DB: API tests read while the run worker writes from another connection."""
    eng = make_engine(f"sqlite:///{tmp_path / 'test.db'}")
    Base.metadata.create_all(eng)
    yield make_session_factory(eng)
    eng.dispose()


@pytest.fixture(autouse=True)
def _fresh_classifier_versions():
    """The classifier-version lookup caches per endpoint URL for the process; tests share fake URLs, so each starts
    from an empty cache (add-classifier-improvement-loop design.md D10)."""
    from app.harness import classifier_versions

    classifier_versions.clear_cache()
    yield
    classifier_versions.clear_cache()


@pytest.fixture(autouse=True)
def _fresh_governance_spec_cache():
    """The governance-spec resolver caches parsed specs per (agent id, revision id) for the process. Revision ids are
    never reused within one database, but every test builds a new one, so each starts from an empty cache."""
    from app.control import governance_spec

    governance_spec.clear_cache()
    yield
    governance_spec.clear_cache()
