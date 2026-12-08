"""PR-5 regression tests for settings data-loss & async eager-load bugs."""

from decimal import Decimal

from backend import models


def test_update_procedure_preserves_code_and_category_when_omitted(
    client, db_session, test_tenant, admin_headers
):
    proc = models.Procedure(
        name="Root Canal",
        code="D3310",
        category="endodontics",
        price=1200.0,
        tenant_id=test_tenant.id,
    )
    db_session.add(proc)
    db_session.commit()
    db_session.refresh(proc)

    resp = client.put(
        f"/api/v1/procedures/{proc.id}",
        json={"name": "Root Canal Molar", "price": 1500.0},
        headers=admin_headers,
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["name"] == "Root Canal Molar"
    assert float(data["price"]) == 1500.0
    assert data["code"] == "D3310"
    assert data["category"] == "endodontics"


def test_get_and_put_price_list_eager_loads_and_preserves_fields(
    client, db_session, test_tenant, admin_headers
):
    proc = models.Procedure(
        name="Composite Filling",
        code="D2391",
        category="restorative",
        price=400.0,
        tenant_id=test_tenant.id,
    )
    provider = models.InsuranceProvider(
        name="AlphaCare",
        code="ALP",
        tenant_id=test_tenant.id,
        is_active=True,
    )
    db_session.add_all([proc, provider])
    db_session.flush()

    pl = models.PriceList(
        tenant_id=test_tenant.id,
        name="Standard List",
        type="cash",
        description="Initial desc",
        coverage_percent=Decimal("80.0000"),
        copay_percent=Decimal("20.0000"),
        copay_fixed=Decimal("50.00"),
        is_default=False,
        is_active=True,
    )
    db_session.add(pl)
    db_session.flush()

    item = models.PriceListItem(
        price_list_id=pl.id,
        procedure_id=proc.id,
        price=Decimal("320.00"),
        discount_percent=Decimal("0.0000"),
    )
    db_session.add(item)
    db_session.commit()

    get_resp = client.get(f"/api/v1/price-lists/{pl.id}", headers=admin_headers)
    assert get_resp.status_code == 200, get_resp.text
    pl_data = get_resp.json()["data"]
    assert len(pl_data["items"]) == 1
    assert pl_data["items"][0]["procedure_name"] == "Composite Filling"

    put_resp = client.put(
        f"/api/v1/price-lists/{pl.id}",
        json={
            "name": "AlphaCare List",
            "type": "insurance",
            "insurance_provider_id": provider.id,
        },
        headers=admin_headers,
    )
    assert put_resp.status_code == 200, put_resp.text

    db_session.expire_all()
    refreshed = db_session.get(models.PriceList, pl.id)
    assert refreshed.name == "AlphaCare List"
    assert refreshed.type == "insurance"
    assert refreshed.insurance_provider_id == provider.id
    assert refreshed.description == "Initial desc"
    assert refreshed.coverage_percent == Decimal("80.0000")
    assert refreshed.copay_fixed == Decimal("50.00")


def test_saved_medication_persists_and_returns_default_dose(
    client, db_session, test_tenant, admin_headers
):
    create_resp = client.post(
        "/api/v1/medications/saved",
        json={
            "name": "Augmentin",
            "strength": "1g",
            "default_dose": "1 tab every 12h for 5 days",
            "notes": "After meals",
        },
        headers=admin_headers,
    )
    assert create_resp.status_code == 200, create_resp.text
    assert create_resp.json()["data"]["default_dose"] == "1 tab every 12h for 5 days"

    list_resp = client.get("/api/v1/medications/saved", headers=admin_headers)
    assert list_resp.status_code == 200, list_resp.text
    items = list_resp.json()["data"]
    assert len(items) == 1
    assert items[0]["default_dose"] == "1 tab every 12h for 5 days"


def test_insurance_list_returns_address_notes_and_put_preserves_omitted(
    client, db_session, test_tenant, admin_headers
):
    provider = models.InsuranceProvider(
        tenant_id=test_tenant.id,
        name="Delta Insurance",
        code="DLT-01",
        contact_email="claims@delta.test",
        contact_phone="01000009999",
        address="15 Tahrir St, Cairo",
        notes="VIP network",
        is_active=True,
    )
    db_session.add(provider)
    db_session.commit()
    db_session.refresh(provider)

    list_resp = client.get("/api/v1/insurance-providers", headers=admin_headers)
    assert list_resp.status_code == 200, list_resp.text
    row = next(r for r in list_resp.json()["data"] if r["id"] == provider.id)
    assert row["address"] == "15 Tahrir St, Cairo"
    assert row["notes"] == "VIP network"

    put_resp = client.put(
        f"/api/v1/insurance-providers/{provider.id}",
        json={"name": "Delta Care Egypt"},
        headers=admin_headers,
    )
    assert put_resp.status_code == 200, put_resp.text

    db_session.expire_all()
    updated = db_session.get(models.InsuranceProvider, provider.id)
    assert updated.name == "Delta Care Egypt"
    assert updated.code == "DLT-01"
    assert updated.contact_email == "claims@delta.test"
    assert updated.contact_phone == "01000009999"
    assert updated.address == "15 Tahrir St, Cairo"
    assert updated.notes == "VIP network"


def test_custom_procedure_prosthodontic_category_enables_and_clears_requires_lab(
    client, db_session, test_tenant, admin_headers
):
    from backend.cache import invalidate_cache

    create_resp = client.post(
        "/api/v1/procedures",
        json={
            "name": "Custom Zircon Crown",
            "price": 3200.0,
            "category": "prosthodontic",
        },
        headers=admin_headers,
    )
    assert create_resp.status_code == 200, create_resp.text
    created_proc = create_resp.json()["data"]
    proc_id = created_proc["id"]

    invalidate_cache("_get_cached_procedures")
    list_resp = client.get("/api/v1/procedures", headers=admin_headers)
    assert list_resp.status_code == 200, list_resp.text
    listed = next(p for p in list_resp.json() if p["id"] == proc_id)
    assert listed["category"] == "prosthodontic"
    assert listed["requires_lab"] is True

    update_resp = client.put(
        f"/api/v1/procedures/{proc_id}",
        json={
            "name": "Custom Zircon Crown",
            "price": 3200.0,
            "category": None,
        },
        headers=admin_headers,
    )
    assert update_resp.status_code == 200, update_resp.text

    invalidate_cache("_get_cached_procedures")
    list_after = client.get("/api/v1/procedures", headers=admin_headers)
    assert list_after.status_code == 200, list_after.text
    listed_after = next(p for p in list_after.json() if p["id"] == proc_id)
    assert listed_after["category"] is None
    assert listed_after["requires_lab"] is False
