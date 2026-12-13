"""
Admin Module Integration Tests
Tests for tenant management: pagination, plan upgrades, and soft deletion.
"""

from backend.models import Tenant, User
from backend.core.permissions import Role
from backend import auth
import sys



def test_get_tenants_pagination(client, db_session, super_admin_headers):
    """Test pagination of tenant list."""
    # 1. Seed 15 tenants
    for i in range(15):
        tenant = Tenant(name=f"Clinic {i}", plan="basic", is_active=True)
        db_session.add(tenant)
    db_session.commit()

    print(f"DEBUG: HEADERS: {super_admin_headers}", file=sys.stderr)

    # 2. Request Page 1 (Limit 10)
    response = client.get(
        "/api/v1/admin/tenants?skip=0&limit=10", headers=super_admin_headers
    )
    assert response.status_code == 200, (
        f"Status {response.status_code}. Detail: {response.text}"
    )
    data = response.json()["data"]
    assert len(data) == 10

    # 3. Request Page 2 (Limit 10)
    response = client.get(
        "/api/v1/admin/tenants?skip=10&limit=10", headers=super_admin_headers
    )
    assert response.status_code == 200, (
        f"Status {response.status_code}. Detail: {response.text}"
    )
    data = response.json()["data"]
    assert len(data) >= 5


def test_update_tenant_plan_upgrade(client, db_session, super_admin_headers):
    """Test upgrading a tenant's plan from basic to premium."""
    # 1. Create a basic tenant
    tenant = Tenant(name="Upgrade Clinic", plan="basic", is_active=True)
    db_session.add(tenant)
    db_session.commit()

    # 2. Send Upgrade Request
    payload = {"plan": "premium", "subscription_end_date": None, "is_active": True}
    response = client.put(
        f"/api/v1/admin/tenants/{tenant.id}", json=payload, headers=super_admin_headers
    )

    # 3. Verify Response and DB
    assert response.status_code == 200, (
        f"Status {response.status_code}. Detail: {response.text}"
    )
    data = response.json()["data"]
    assert data["plan"] == "premium"

    db_session.refresh(tenant)
    assert tenant.plan == "premium"


def test_soft_delete_tenant(client, db_session, super_admin_headers):
    """Test soft deletion of a tenant and cascade to users."""
    # 1. Create Tenant and Admin User
    tenant = Tenant(name="Closing Clinic", plan="basic", is_active=True)
    db_session.add(tenant)
    db_session.commit()

    admin_user = User(
        username="clinic_admin",
        email="admin@clinic.com",
        hashed_password="pw",
        role=Role.MANAGER.value,
        tenant_id=tenant.id,
        is_active=True,
    )
    db_session.add(admin_user)
    db_session.commit()

    # 2. Send Delete Request
    response = client.delete(
        f"/api/v1/admin/tenants/{tenant.id}", headers=super_admin_headers
    )
    assert response.status_code == 200, (
        f"Status {response.status_code}. Detail: {response.text}"
    )

    # 3. Verify Soft Delete (Not Hard Delete)
    db_session.expire_all()  # invalidate cache
    updated_tenant = db_session.query(Tenant).filter(Tenant.id == tenant.id).first()
    updated_user = db_session.query(User).filter(User.id == admin_user.id).first()

    # Tenant Checks
    assert updated_tenant.is_deleted is True
    assert updated_tenant.is_active is False
    assert updated_tenant.deleted_at is not None

    # Cascading User Check
    assert updated_user.is_deleted is True
    assert updated_user.is_active is False


def test_get_tenants_search_ordering_and_wildcard_escape(client, db_session, super_admin_headers):
    """Search finds clinics past page 1, ranks exact matches first, and escapes LIKE wildcards."""
    # Seed > 10 clinics before creating the target clinic so it falls past a small page boundary
    for i in range(12):
        db_session.add(Tenant(name=f"Smoke Clinic {i}", domain=f"smoke{i}", plan="trial", is_active=True))
    exact_tenant = Tenant(name="test", domain="test", plan="vip", is_active=True)
    prefix_tenant = Tenant(name="test2", domain="test2", plan="vip", is_active=True)
    contains_tenant = Tenant(name="Alpha test Clinic", domain="alpha", plan="basic", is_active=True)
    percent_tenant = Tenant(name="100% Dental", domain="pct100", plan="basic", is_active=True)
    db_session.add_all([prefix_tenant, contains_tenant, exact_tenant, percent_tenant])
    db_session.commit()

    # Deterministic id ASC pagination
    page1 = client.get("/api/v1/admin/tenants?skip=0&limit=5", headers=super_admin_headers)
    assert page1.status_code == 200
    page1_ids = [t["id"] for t in page1.json()["data"]]
    assert page1_ids == sorted(page1_ids)

    # Search finds 'test' even with limit=5 and ranks exact match first, prefix second
    search_resp = client.get(
        "/api/v1/admin/tenants",
        params={"skip": 0, "limit": 5, "search": "test"},
        headers=super_admin_headers,
    )
    assert search_resp.status_code == 200
    names = [t["name"] for t in search_resp.json()["data"]]
    assert "test" in names
    assert names[0] == "test"
    assert names.index("test2") < names.index("Alpha test Clinic")

    # LIKE wildcards '%' and '_' must be escaped literally
    wildcard_resp = client.get(
        "/api/v1/admin/tenants",
        params={"search": "100%"},
        headers=super_admin_headers,
    )
    assert wildcard_resp.status_code == 200
    wildcard_names = [t["name"] for t in wildcard_resp.json()["data"]]
    assert wildcard_names == ["100% Dental"]


def test_global_admin_search_finds_tenants_and_users_and_requires_super_admin(
    client, db_session, super_admin_headers, admin_headers
):
    """GET /api/v1/admin/system/search returns both matching clinics and active users, and rejects non-super-admins."""
    # Non-super-admin must get 403
    forbidden_resp = client.get("/api/v1/admin/system/search", params={"q": "test"}, headers=admin_headers)
    assert forbidden_resp.status_code == 403

    # Seed > 10 smoke tenants before 'test' so naive limit-100/no-order queries could miss it
    for i in range(12):
        db_session.add(Tenant(name=f"Dentix smoke {i}", domain=f"smk{i}", plan="trial", is_active=True))
    t_test = Tenant(name="test", domain="test", plan="vip", is_active=True)
    db_session.add(t_test)
    db_session.commit()
    db_session.refresh(t_test)

    active_user = User(
        username="test",
        email="test@example.com",
        hashed_password="pw",
        role=Role.RECEPTIONIST.value,
        tenant_id=t_test.id,
        is_active=True,
        is_deleted=False,
    )
    deleted_user = User(
        username="test_deleted",
        email="deleted@example.com",
        hashed_password="pw",
        role=Role.DOCTOR.value,
        tenant_id=t_test.id,
        is_active=False,
        is_deleted=True,
    )
    db_session.add_all([active_user, deleted_user])
    db_session.commit()

    resp = client.get("/api/v1/admin/system/search", params={"q": "test"}, headers=super_admin_headers)
    assert resp.status_code == 200
    items = resp.json()["data"]

    tenant_items = [item for item in items if item["type"] == "tenant"]
    user_items = [item for item in items if item["type"] == "user"]

    assert any(item["title"] == "test" and item["url"] == f"/admin/tenants?id={t_test.id}" for item in tenant_items)
    assert any(item["title"] == "test" and item["url"] == "/admin/users?search=test" for item in user_items)
    assert all(item["title"] != "test_deleted" for item in user_items)

    # Wildcard '%' must not match unrelated records
    pct_resp = client.get("/api/v1/admin/system/search", params={"q": "%%"}, headers=super_admin_headers)
    assert pct_resp.status_code == 200
    assert pct_resp.json()["data"] == []
