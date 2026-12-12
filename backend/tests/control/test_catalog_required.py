"""add-shared-control-plane task 4.2: `require_catalog_routing` in the org baseline."""

from __future__ import annotations

from app.harness.org_policy import OrgBaseline
from app.harness.spec import AgentSpec
from app.harness.validate import platform_issues
from tests.harness import specs


def _rules(spec, session, org):
    return {(i.path, i.rule) for i in platform_issues(session, AgentSpec.model_validate(spec), org)}


def test_every_hosted_router_routes_by_the_catalog_so_the_option_never_rejects_one(session):
    """Hosted routers route by the catalog by construction (classic rules routing was removed); the option now only
    governs external routers' turns (see reconcile's `catalog_bypass`)."""
    required = OrgBaseline(require_catalog_routing=True)
    assert ("driver.rules", "catalog_routing_required") not in _rules(specs.catalog_router(), session, required)


def test_the_option_is_omitted_from_the_stored_form_while_off():
    assert "require_catalog_routing" not in OrgBaseline().model_dump()
    assert OrgBaseline(require_catalog_routing=True).model_dump()["require_catalog_routing"] is True
    assert "min_external_enforcement" not in OrgBaseline().model_dump()


