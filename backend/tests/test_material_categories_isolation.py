"""Tenant isolation coverage for material_categories (PR-1A)."""

import os
import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend import models, schemas
from backend.routers import inventory as inventory_router
from backend.services.tenant_archive_export import export_clinic_archive_data
from backend.services.tenant_archive_registry import ARCHIVE_COLUMNS

TENANT_A_ID = 88001
TENANT_B_ID = 88002


def _user(tenant_id: int, user_id: int = 1) -> SimpleNamespace:
    return SimpleNamespace(id=user_id, tenant_id=tenant_id)


async def _create_tenants(db, *tenant_ids: int) -> None:
    for tenant_id in tenant_ids:
        db.add(models.Tenant(id=tenant_id, name=f"Material Category Tenant {tenant_id}"))
    await db.commit()


@pytest.mark.asyncio
async def test_tenant_category_create_and_get_isolation(async_db_session):
    db = async_db_session
    await _create_tenants(db, TENANT_A_ID, TENANT_B_ID)

    shared_category = models.MaterialCategory(
        tenant_id=None,
        name_en="Shared Restoratives",
        name_ar="ترميمات مشتركة",
    )
    db.add(shared_category)
    await db.commit()
    await db.refresh(shared_category)

    user_a = _user(TENANT_A_ID, 11)
    user_b = _user(TENANT_B_ID, 12)

    response = await inventory_router.create_material_category(
        category=schemas.inventory.MaterialCategoryCreate(
            name_en="Implant Systems",
            name_ar="أنظمة الزرعات",
        ),
        db=db,
        current_user=user_a,
    )
    created = response["data"]

    assert created.tenant_id == TENANT_A_ID

    persisted = (
        await db.execute(
            select(models.MaterialCategory).where(
                models.MaterialCategory.id == created.id
            )
        )
    ).scalars().one()
    assert persisted.tenant_id == TENANT_A_ID

    listed_a = (
        await inventory_router.get_material_categories(db=db, current_user=user_a)
    )["data"]
    ids_a = {category.id for category in listed_a}
    assert {shared_category.id, created.id} <= ids_a

    listed_b = (
        await inventory_router.get_material_categories(db=db, current_user=user_b)
    )["data"]
    ids_b = {category.id for category in listed_b}
    assert shared_category.id in ids_b
    assert created.id not in ids_b
    assert all(
        category.tenant_id in (None, TENANT_B_ID) for category in listed_b
    )


@pytest.mark.asyncio
async def test_tenant_cannot_assign_other_tenants_category_to_material(async_db_session):
    db = async_db_session
    await _create_tenants(db, TENANT_A_ID, TENANT_B_ID)

    user_a = _user(TENANT_A_ID, 11)
    user_b = _user(TENANT_B_ID, 12)

    category_response = await inventory_router.create_material_category(
        category=schemas.inventory.MaterialCategoryCreate(
            name_en="Tenant A Custom Category",
            name_ar="فئة خاصة بالعيادة أ",
        ),
        db=db,
        current_user=user_a,
    )
    tenant_a_category_id = category_response["data"].id

    with pytest.raises(HTTPException) as create_exc:
        await inventory_router.create_material(
            material=schemas.inventory.MaterialCreate(
                name="Cross Tenant Material",
                type="DIVISIBLE",
                base_unit="g",
                category_id=tenant_a_category_id,
            ),
            db=db,
            current_user=user_b,
        )
    assert create_exc.value.status_code in (400, 404)

    material_count = await db.scalar(
        select(func.count(models.Material.id)).where(
            models.Material.tenant_id == TENANT_B_ID
        )
    )
    assert material_count == 0

    valid_material_response = await inventory_router.create_material(
        material=schemas.inventory.MaterialCreate(
            name="Tenant B Material",
            type="DIVISIBLE",
            base_unit="g",
        ),
        db=db,
        current_user=user_b,
    )
    material_id = valid_material_response["data"].id

    with pytest.raises(HTTPException) as update_exc:
        await inventory_router.update_material(
            material_id=material_id,
            data=schemas.inventory.MaterialUpdate(
                category_id=tenant_a_category_id,
            ),
            db=db,
            current_user=user_b,
        )
    assert update_exc.value.status_code in (400, 404)

    material = await db.get(models.Material, material_id)
    assert material.category_id is None


@pytest.mark.asyncio
async def test_same_category_name_allowed_across_tenants(async_db_session):
    db = async_db_session
    await _create_tenants(db, TENANT_A_ID, TENANT_B_ID)

    user_a = _user(TENANT_A_ID, 11)
    user_b = _user(TENANT_B_ID, 12)

    response_a = await inventory_router.create_material_category(
        category=schemas.inventory.MaterialCategoryCreate(
            name_en="Premium Implants",
            name_ar="زرعات متميزة",
        ),
        db=db,
        current_user=user_a,
    )
    response_b = await inventory_router.create_material_category(
        category=schemas.inventory.MaterialCategoryCreate(
            name_en="premium implants",
            name_ar="زرعات متميزة - ب",
        ),
        db=db,
        current_user=user_b,
    )

    category_a = response_a["data"]
    category_b = response_b["data"]

    assert category_a.id != category_b.id
    assert category_a.tenant_id == TENANT_A_ID
    assert category_b.tenant_id == TENANT_B_ID

    count = await db.scalar(
        select(func.count(models.MaterialCategory.id)).where(
            func.lower(models.MaterialCategory.name_en) == "premium implants"
        )
    )
    assert count == 2


@pytest.mark.asyncio
async def test_global_category_name_reused_instead_of_duplicated(async_db_session):
    db = async_db_session
    await _create_tenants(db, TENANT_A_ID)

    global_category = models.MaterialCategory(
        tenant_id=None,
        name_en="Infection Control",
        name_ar="مكافحة العدوى",
    )
    db.add(global_category)
    await db.commit()
    await db.refresh(global_category)

    response = await inventory_router.create_material_category(
        category=schemas.inventory.MaterialCategoryCreate(
            name_en="  infection control  ",
            name_ar="مكافحة العدوى",
        ),
        db=db,
        current_user=_user(TENANT_A_ID, 11),
    )

    assert response["data"].id == global_category.id
    assert response["data"].tenant_id is None

    count = await db.scalar(
        select(func.count(models.MaterialCategory.id)).where(
            func.lower(models.MaterialCategory.name_en) == "infection control"
        )
    )
    assert count == 1


@pytest.mark.asyncio
async def test_archive_exports_only_current_tenant_material_categories(async_db_session):
    db = async_db_session
    await _create_tenants(db, TENANT_A_ID, TENANT_B_ID)

    category_a = models.MaterialCategory(
        tenant_id=TENANT_A_ID,
        name_en="Archive Tenant A Category",
        name_ar="فئة أرشيف أ",
    )
    category_b = models.MaterialCategory(
        tenant_id=TENANT_B_ID,
        name_en="Archive Tenant B Category",
        name_ar="فئة أرشيف ب",
    )
    global_category = models.MaterialCategory(
        tenant_id=None,
        name_en="Archive Global Category",
        name_ar="فئة أرشيف عامة",
    )
    db.add_all([category_a, category_b, global_category])
    await db.commit()
    for category in (category_a, category_b, global_category):
        await db.refresh(category)

    assert "material_categories" in ARCHIVE_COLUMNS

    payload = await export_clinic_archive_data(
        db, TENANT_A_ID, validate_restore=False
    )
    rows = payload["data"]["material_categories"]

    exported_ids = {row["id"] for row in rows}
    assert exported_ids == {category_a.id}
    assert all(row["tenant_id"] == TENANT_A_ID for row in rows)
    assert global_category.id not in exported_ids
    assert category_b.id not in exported_ids
    assert set(rows[0]) == set(ARCHIVE_COLUMNS["material_categories"])


def _postgres_test_url() -> str:
    raw_database_url = os.getenv("DATABASE_URL", "")
    if raw_database_url.startswith("postgresql"):
        return raw_database_url
    test_database_url = os.getenv("TEST_DATABASE_URL", "")
    if test_database_url.startswith("postgresql"):
        return test_database_url
    return ""


def _asyncpg_url(url: str) -> str:
    if url.startswith("postgresql+asyncpg://"):
        return url
    if url.startswith("postgres://"):
        return "postgresql+asyncpg://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        return "postgresql+asyncpg://" + url[len("postgresql://"):]
    return url


async def _set_rls_tenant(conn, tenant_id: int) -> None:
    await conn.execute(
        text("SELECT set_config('rls.tenant_id', :tid, true)"),
        {"tid": str(tenant_id)},
    )


@pytest.mark.asyncio
@pytest.mark.skipif(
    not os.getenv("DATABASE_URL", "").startswith("postgresql")
    and not os.getenv("TEST_DATABASE_URL", "").startswith("postgresql"),
    reason="PostgreSQL DATABASE_URL required",
)
async def test_material_categories_postgres_rls_isolation():
    app_url = _postgres_test_url()
    system_url = os.getenv("SYSTEM_DATABASE_URL", "")
    if not system_url.startswith(("postgresql://", "postgres://", "postgresql+asyncpg://")):
        pytest.skip("SYSTEM_DATABASE_URL required for PostgreSQL RLS fixture setup")

    token = uuid.uuid4().hex[:12]
    app_engine = create_async_engine(_asyncpg_url(app_url), future=True)
    system_engine = create_async_engine(_asyncpg_url(system_url), future=True)
    system_session_factory = async_sessionmaker(
        system_engine, expire_on_commit=False
    )
    created_category_ids: list[int] = []
    created_tenant_ids: list[int] = []

    try:
        async with system_session_factory() as system_db:
            for tenant_id, tenant_name in (
                (TENANT_A_ID, "Material Category RLS Tenant A"),
                (TENANT_B_ID, "Material Category RLS Tenant B"),
            ):
                existing_tenant = await system_db.get(models.Tenant, tenant_id)
                if existing_tenant is None:
                    system_db.add(
                        models.Tenant(id=tenant_id, name=tenant_name)
                    )
                    created_tenant_ids.append(tenant_id)

            await system_db.flush()

            category_a = models.MaterialCategory(
                tenant_id=TENANT_A_ID,
                name_en=f"rls-a-{token}",
                name_ar="فئة عزل أ",
            )
            category_b = models.MaterialCategory(
                tenant_id=TENANT_B_ID,
                name_en=f"rls-b-{token}",
                name_ar="فئة عزل ب",
            )
            global_category = models.MaterialCategory(
                tenant_id=None,
                name_en=f"rls-global-{token}",
                name_ar="فئة عزل عامة",
            )
            system_db.add_all([category_a, category_b, global_category])
            await system_db.commit()
            for category in (category_a, category_b, global_category):
                await system_db.refresh(category)
            category_a_id = category_a.id
            category_b_id = category_b.id
            global_category_id = global_category.id
            created_category_ids = [
                category_a_id,
                category_b_id,
                global_category_id,
            ]

        async with app_engine.connect() as conn:
            role = (
                await conn.execute(
                    text(
                        "SELECT current_user, rolbypassrls "
                        "FROM pg_roles WHERE rolname = current_user"
                    )
                )
            ).one()
            assert role[1] is False

            flags = (
                await conn.execute(
                    text(
                        "SELECT relrowsecurity, relforcerowsecurity "
                        "FROM pg_class "
                        "WHERE relname = 'material_categories' "
                        "AND relnamespace = 'public'::regnamespace"
                    )
                )
            ).one()
            assert flags[0] is True
            assert flags[1] is True

        async with app_engine.begin() as conn:
            await _set_rls_tenant(conn, TENANT_A_ID)
            rows_a = (
                await conn.execute(
                    text("SELECT id, tenant_id FROM material_categories")
                )
            ).all()
        seen_a = {row[0]: row[1] for row in rows_a}
        assert global_category_id in seen_a
        assert seen_a[global_category_id] is None
        assert seen_a.get(category_a_id) == TENANT_A_ID
        assert category_b_id not in seen_a
        assert all(
            tenant_id in (None, TENANT_A_ID) for tenant_id in seen_a.values()
        )

        async with app_engine.begin() as conn:
            await _set_rls_tenant(conn, TENANT_B_ID)
            rows_b = (
                await conn.execute(
                    text("SELECT id, tenant_id FROM material_categories")
                )
            ).all()
        seen_b = {row[0]: row[1] for row in rows_b}
        assert global_category_id in seen_b
        assert seen_b[global_category_id] is None
        assert seen_b.get(category_b_id) == TENANT_B_ID
        assert category_a_id not in seen_b
        assert all(
            tenant_id in (None, TENANT_B_ID) for tenant_id in seen_b.values()
        )

        async def attempt_insert(row_tenant_id, label):
            async with app_engine.begin() as conn:
                await _set_rls_tenant(conn, TENANT_B_ID)
                await conn.execute(
                    text(
                        "INSERT INTO material_categories "
                        "(tenant_id, name_en, name_ar) "
                        "VALUES (CAST(:tenant_id AS INTEGER), :name_en, :name_ar)"
                    ),
                    {
                        "tenant_id": row_tenant_id,
                        "name_en": f"rls-deny-{label}-{token}",
                        "name_ar": "محاولة مرفوضة",
                    },
                )

        for forbidden_tenant_id, label in (
            (None, "null"),
            (TENANT_A_ID, "tenant-a"),
        ):
            with pytest.raises(SQLAlchemyError) as exc_info:
                await attempt_insert(forbidden_tenant_id, label)
            error_text = (
                f"{exc_info.value} {getattr(exc_info.value, 'orig', '')}"
            ).lower()
            assert "row-level security" in error_text

        async with app_engine.begin() as conn:
            await _set_rls_tenant(conn, TENANT_B_ID)
            for target_id in (category_a_id, global_category_id):
                update_result = await conn.execute(
                    text(
                        "UPDATE material_categories SET name_en = :name_en "
                        "WHERE id = :category_id"
                    ),
                    {
                        "name_en": f"rls-hijack-{target_id}-{token}",
                        "category_id": target_id,
                    },
                )
                assert update_result.rowcount == 0

                delete_result = await conn.execute(
                    text("DELETE FROM material_categories WHERE id = :category_id"),
                    {"category_id": target_id},
                )
                assert delete_result.rowcount == 0

        async with system_session_factory() as system_db:
            remaining = (
                await system_db.execute(
                    select(models.MaterialCategory).where(
                        models.MaterialCategory.id.in_(
                            [category_a_id, category_b_id, global_category_id]
                        )
                    )
                )
            ).scalars().all()
            assert {category.id for category in remaining} == {
                category_a_id,
                category_b_id,
                global_category_id,
            }
    finally:
        try:
            if created_category_ids or created_tenant_ids:
                async with system_session_factory() as cleanup_db:
                    if created_category_ids:
                        await cleanup_db.execute(
                            delete(models.MaterialCategory).where(
                                models.MaterialCategory.id.in_(
                                    created_category_ids
                                )
                            )
                        )
                    if created_tenant_ids:
                        await cleanup_db.execute(
                            delete(models.Tenant).where(
                                models.Tenant.id.in_(created_tenant_ids)
                            )
                        )
                    await cleanup_db.commit()
        finally:
            await app_engine.dispose()
            await system_engine.dispose()
