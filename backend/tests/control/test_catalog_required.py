"""add-shared-control-plane task 4.2: `require_catalog_routing` in the org baseline."""

from __future__ import annotations

from app.harness.org_policy import OrgBaseline, compliance_report
from app.harness.spec import AgentSpec
from app.harness.validate import platform_issues
from tests.harness import specs


def _rules(spec, session, org):
    return {(i.path, i.rule) for i in platform_issues(session, AgentSpec.model_validate(spec), org)}


def test_a_hosted_router_off_the_catalog_is_rejected_only_when_required(session):
    rules_router = specs.reference("router")
    required, optional = OrgBaseline(require_catalog_routing=True), OrgBaseline()
    assert ("driver.rules", "catalog_routing_required") in _rules(rules_router, session, required)
    assert ("driver.rules", "catalog_routing_required") not in _rules(rules_router, session, optional)
    assert ("driver.rules", "catalog_routing_required") not in _rules(specs.catalog_router(), session, required)


def test_the_option_is_omitted_from_the_stored_form_while_off():
    assert "require_catalog_routing" not in OrgBaseline().model_dump()
    assert OrgBaseline(require_catalog_routing=True).model_dump()["require_catalog_routing"] is True
    assert "min_external_enforcement" not in OrgBaseline().model_dump()


def test_the_compliance_report_lists_routers_off_the_catalog(session):
    from tests.harness.fakes import make_hosted

    make_hosted(session, specs.reference("router"))
    report = compliance_report(session, baseline=OrgBaseline(require_catalog_routing=True))
    rules = {i["rule"] for entry in report["out_of_compliance"] for i in entry["issues"]}
    assert "catalog_routing_required" in rules
