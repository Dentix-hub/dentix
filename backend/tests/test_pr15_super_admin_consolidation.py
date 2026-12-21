"""PR-15 regression tests: consolidated require_super_admin dependency across all admin routers."""

import pytest

from backend.core.permissions import require_super_admin
from backend.routers import (
    admin_audit,
    admin_features,
    admin_security,
    admin_stats,
    admin_subscriptions,
    admin_system,
    admin_tenants,
    notifications,
    support,
    system_admin,
)


@pytest.mark.parametrize(
    "router_module",
    [
        admin_tenants,
        admin_audit,
        support,
        admin_system,
        system_admin,
        admin_subscriptions,
        notifications,
        admin_stats,
    ],
)
def test_routers_share_canonical_require_super_admin(router_module):
    assert router_module.require_super_admin is require_super_admin


@pytest.mark.parametrize("router_module", [admin_security, admin_features])
def test_legacy_get_super_admin_aliases_canonical_dependency(router_module):
    assert router_module.get_super_admin is require_super_admin


@pytest.mark.parametrize(
    "endpoint",
    [
        "/api/v1/admin/tenants",
        "/api/v1/admin/stats",
        "/api/v1/admin/audit-logs",
        "/api/v1/admin/security/stats",
        "/api/v1/admin/system/logs",
        "/api/v1/admin/subscriptions/plans",
        "/api/v1/admin/features",
        "/api/v1/support/messages",
    ],
)
def test_consolidated_super_admin_endpoints_enforce_403_for_admin_and_200_for_super_admin(
    client, admin_headers, super_admin_headers, endpoint
):
    assert client.get(endpoint, headers=admin_headers).status_code == 403
    ok = client.get(endpoint, headers=super_admin_headers)
    assert ok.status_code == 200, f"{endpoint}: {ok.status_code} {ok.text}"


def test_super_admin_features_lists_clinical_treatment_plans_disabled_by_default(
    client, super_admin_headers
):
    res = client.get("/api/v1/admin/features", headers=super_admin_headers)
    assert res.status_code == 200
    payload = res.json()
    flags = payload.get("data", payload) if isinstance(payload, dict) else payload
    match = next((f for f in flags if f.get("key") == "clinical_treatment_plans"), None)
    assert match is not None
    assert match["is_global_enabled"] is False
    assert match["rollout_percentage"] == 0
