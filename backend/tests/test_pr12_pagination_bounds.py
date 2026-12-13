"""PR-12 regression tests enforcing pagination bounds (skip >= 0, 1 <= limit <= cap)."""

import pytest

CLINIC_LIST_ENDPOINTS = [
    ("/api/v1/patients", 100),
    ("/api/v1/appointments", 100),
    ("/api/v1/users", 200),
    ("/api/v1/payments", 200),
    ("/api/v1/expenses", 200),
    ("/api/v1/procedures", 200),
]

SUPER_ADMIN_LIST_ENDPOINTS = [
    ("/api/v1/admin/tenants", 200),
    ("/api/v1/admin/users", 200),
    ("/api/v1/admin/system/logs", 200),
]


@pytest.mark.parametrize("endpoint,max_limit", CLINIC_LIST_ENDPOINTS)
def test_clinic_endpoints_enforce_pagination_bounds(client, admin_headers, endpoint, max_limit):
    assert client.get(endpoint, params={"limit": max_limit + 1}, headers=admin_headers).status_code == 422
    assert client.get(endpoint, params={"limit": 0}, headers=admin_headers).status_code == 422
    assert client.get(endpoint, params={"skip": -1}, headers=admin_headers).status_code == 422

    ok_resp = client.get(endpoint, params={"limit": max_limit, "skip": 0}, headers=admin_headers)
    assert ok_resp.status_code == 200, f"{endpoint}: {ok_resp.status_code} {ok_resp.text}"


@pytest.mark.parametrize("endpoint,max_limit", SUPER_ADMIN_LIST_ENDPOINTS)
def test_super_admin_endpoints_enforce_pagination_bounds(client, super_admin_headers, endpoint, max_limit):
    assert client.get(endpoint, params={"limit": max_limit + 1}, headers=super_admin_headers).status_code == 422
    assert client.get(endpoint, params={"limit": 0}, headers=super_admin_headers).status_code == 422
    assert client.get(endpoint, params={"skip": -1}, headers=super_admin_headers).status_code == 422

    ok_resp = client.get(endpoint, params={"limit": max_limit, "skip": 0}, headers=super_admin_headers)
    assert ok_resp.status_code == 200, f"{endpoint}: {ok_resp.status_code} {ok_resp.text}"
