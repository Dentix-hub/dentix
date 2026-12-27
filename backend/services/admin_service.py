"""
Admin Service for Smart Clinic Management System.

Handles tenant management, user administration, and super admin operations.
Extracted from routers/admin.py to follow service layer pattern.
"""

import logging
from urllib.parse import quote
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import case, delete, func, or_, select
from sqlalchemy.orm import joinedload
from datetime import datetime, timezone
from typing import List, Dict, Any, Optional

from backend import models
from backend.core.permissions import Role

logger = logging.getLogger(__name__)


class AdminService:
    """Service for admin and tenant management operations."""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_all_tenants(
        self,
        skip: int = 0,
        limit: int = 100,
        search: Optional[str] = None,
    ) -> List[models.Tenant]:
        """Get all tenants with deterministic ordering, optional search, and pagination.

        Eager-loads subscription_plan to avoid MissingGreenlet when the
        Pydantic response schema (Tenant.subscription_plan) serializes
        the relationship post-await — async greenlet context is gone
        by then, so lazy access raises MissingGreenlet.
        """
        stmt = select(models.Tenant).options(joinedload(models.Tenant.subscription_plan))
        trimmed = search.strip() if isinstance(search, str) else ""
        if trimmed:
            q_lower = trimmed.lower()
            name_lower = func.lower(func.coalesce(models.Tenant.name, ""))
            filters = [
                name_lower.contains(q_lower, autoescape=True),
                func.lower(func.coalesce(models.Tenant.domain, "")).contains(
                    q_lower, autoescape=True
                ),
                func.lower(func.coalesce(models.Tenant.contact_phone, "")).contains(
                    q_lower, autoescape=True
                ),
                func.lower(func.coalesce(models.Tenant.clinic_phone, "")).contains(
                    q_lower, autoescape=True
                ),
            ]
            if trimmed.isdigit():
                filters.append(models.Tenant.id == int(trimmed))
            stmt = stmt.where(or_(*filters)).order_by(
                case(
                    (name_lower == q_lower, 0),
                    (name_lower.startswith(q_lower, autoescape=True), 1),
                    else_=2,
                ),
                models.Tenant.id.asc(),
            )
        else:
            stmt = stmt.order_by(models.Tenant.id.asc())

        stmt = stmt.offset(skip).limit(limit)
        res = await self.db.execute(stmt)
        return list(res.scalars().unique().all())

    async def get_tenant_by_id(self, tenant_id: int) -> Optional[models.Tenant]:
        """Get a single tenant by ID.

        Eager-loads subscription_plan to avoid MissingGreenlet when
        callers serialize the returned object via Pydantic (e.g.
        assign-plan flow in routers/admin_tenants.py).
        """
        stmt = (
            select(models.Tenant)
            .options(joinedload(models.Tenant.subscription_plan))
            .where(models.Tenant.id == tenant_id)
        )
        res = await self.db.execute(stmt)
        return res.scalar_one_or_none()

    async def update_tenant(
        self,
        tenant_id: int,
        plan: str = None,
        is_active: bool = None,
        subscription_end_date: datetime = None,
    ) -> Optional[models.Tenant]:
        """Update tenant subscription details."""
        tenant = await self.get_tenant_by_id(tenant_id)
        if not tenant:
            return None

        if plan is not None:
            tenant.plan = plan
        if is_active is not None:
            tenant.is_active = is_active
        if subscription_end_date is not None:
            tenant.subscription_end_date = subscription_end_date

        await self.db.commit()
        await self.db.refresh(tenant)
        return tenant

    async def archive_tenant(self, tenant_id: int) -> Optional[models.Tenant]:
        """Soft delete (archive) a tenant."""
        tenant = await self.get_tenant_by_id(tenant_id)
        if not tenant:
            return None

        tenant.is_deleted = True
        tenant.deleted_at = datetime.now(timezone.utc)
        tenant.is_active = False

        # Also deactivate the manager user
        stmt = select(models.User).where(
            models.User.tenant_id == tenant.id,
            models.User.role == Role.MANAGER.value
        )
        res = await self.db.execute(stmt)
        manager = res.scalar_one_or_none()

        if manager:
            manager.is_deleted = True
            manager.is_active = False

        await self.db.commit()
        return tenant

    async def get_tenant_detailed_stats(self, tenant_id: int) -> Dict[str, Any]:
        """Get comprehensive detailed statistics for a specific tenant."""
        patient_count_stmt = select(func.count(models.Patient.id)).where(models.Patient.tenant_id == tenant_id)
        patient_count = (await self.db.execute(patient_count_stmt)).scalar() or 0

        appointment_count_stmt = select(func.count(models.Appointment.id)).where(models.Appointment.tenant_id == tenant_id)
        appointment_count = (await self.db.execute(appointment_count_stmt)).scalar() or 0

        # Revenue from treatments (internal to the clinic)
        total_revenue_stmt = select(func.sum(models.Payment.amount)).where(
            models.Payment.tenant_id == tenant_id,
            models.Payment.is_voided.is_(False),
        )
        total_revenue = (await self.db.execute(total_revenue_stmt)).scalar() or 0

        user_count_stmt = select(func.count(models.User.id)).where(
            models.User.tenant_id == tenant_id,
            models.User.is_deleted == False  # noqa: E712
        )
        user_count = (await self.db.execute(user_count_stmt)).scalar() or 0

        # Last activity
        last_activity_stmt = select(models.AuditLog).where(
            models.AuditLog.tenant_id == tenant_id
        ).order_by(models.AuditLog.created_at.desc()).limit(1)
        last_activity = (await self.db.execute(last_activity_stmt)).scalars().first()

        return {
            "patients_count": patient_count,
            "appointments_count": appointment_count,
            "total_revenue": float(total_revenue),
            "users_count": user_count,
            "last_activity": last_activity.created_at if last_activity else None,
            "last_activity_desc": last_activity.action if last_activity else None
        }

    async def get_users_for_tenant(self, tenant_id: int) -> List[models.User]:
        """Get all users belonging to a tenant."""
        stmt = select(models.User).where(
            models.User.tenant_id == tenant_id,
            models.User.is_deleted == False  # noqa: E712
        )
        res = await self.db.execute(stmt)
        return list(res.scalars().all())

    async def get_all_users(self, skip: int = 0, limit: int = 100) -> List[models.User]:
        """Get all users across all tenants (for super admin)."""
        stmt = select(models.User).offset(skip).limit(limit)
        res = await self.db.execute(stmt)
        return list(res.scalars().all())

    async def deactivate_user(self, user_id: int) -> Optional[models.User]:
        """Deactivate a user account."""
        stmt = select(models.User).where(models.User.id == user_id)
        res = await self.db.execute(stmt)
        user = res.scalar_one_or_none()
        if not user:
            return None

        user.is_active = False
        from backend.services.auth_service import AuthService

        await AuthService.revoke_all_user_sessions(self.db, user.id, commit=False)
        await self.db.commit()
        return user

    async def activate_user(self, user_id: int) -> Optional[models.User]:
        """Activate a user account."""
        stmt = select(models.User).where(models.User.id == user_id)
        res = await self.db.execute(stmt)
        user = res.scalar_one_or_none()
        if not user:
            return None

        if user.tenant_id and not user.is_active:
            from backend.services.account_admission_service import AccountAdmissionService

            await AccountAdmissionService.admit_active_account(
                self.db, tenant_id=user.tenant_id, target_user_id=user.id
            )

        user.is_active = True
        await self.db.commit()
        return user

    async def restore_tenant(self, tenant_id: int) -> Optional[models.Tenant]:
        """Restore a soft-deleted tenant."""
        tenant = await self.get_tenant_by_id(tenant_id)
        if not tenant:
            return None

        tenant.is_deleted = False
        tenant.deleted_at = None
        tenant.is_active = True

        # Restore manager user
        stmt = select(models.User).where(
            models.User.tenant_id == tenant.id,
            models.User.role == Role.MANAGER.value
        )
        res = await self.db.execute(stmt)
        manager = res.scalar_one_or_none()

        if manager:
            manager.is_deleted = False
            manager.is_active = True

        await self.db.commit()
        return tenant

    async def permanently_delete_tenant(self, tenant_id: int) -> bool:
        """
        Hard delete a tenant and all related data.
        WARNING: This is irreversible.

        Uses dynamic model discovery to find ALL tables with tenant_id,
        ensuring no FK constraints are missed even as new models are added.
        """
        from backend.models.base import Base

        try:
            tenant = await self.get_tenant_by_id(tenant_id)
            if not tenant:
                return False

            # Dynamically find ALL models with tenant_id column
            tenant_models = []
            for mapper in Base.registry.mappers:
                model_class = mapper.class_
                if hasattr(model_class, "tenant_id") and model_class.__name__ != "Tenant":
                    tenant_models.append(model_class)

            # Also find models with user_id (for user-linked tables)
            user_models = []
            for mapper in Base.registry.mappers:
                model_class = mapper.class_
                if hasattr(model_class, "user_id") and not hasattr(model_class, "tenant_id"):
                    user_models.append(model_class)

            # Also find models with patient_id (for patient-linked tables)
            patient_models = []
            for mapper in Base.registry.mappers:
                model_class = mapper.class_
                if hasattr(model_class, "patient_id") and not hasattr(model_class, "tenant_id"):
                    patient_models.append(model_class)

            # 1. Get user IDs for this tenant
            stmt = select(models.User.id).where(models.User.tenant_id == tenant.id)
            user_ids = list((await self.db.execute(stmt)).scalars().all())

            # 2. Get patient IDs for this tenant
            stmt = select(models.Patient.id).where(models.Patient.tenant_id == tenant.id)
            patient_ids = list((await self.db.execute(stmt)).scalars().all())

            # 3. Delete from user-linked tables (no tenant_id)
            if user_ids:
                for model_class in user_models:
                    try:
                        async with self.db.begin_nested():
                            stmt = delete(model_class).where(model_class.user_id.in_(user_ids))
                            await self.db.execute(stmt)
                    except Exception as e:
                        logger.warning("Failed to clean %s (user): %s", model_class.__name__, e)

            # 4. Delete from patient-linked tables (no tenant_id)
            if patient_ids:
                for model_class in patient_models:
                    try:
                        async with self.db.begin_nested():
                            stmt = delete(model_class).where(model_class.patient_id.in_(patient_ids))
                            await self.db.execute(stmt)
                    except Exception as e:
                        logger.warning("Failed to clean %s (patient): %s", model_class.__name__, e)

            # 5. Delete ALL tenant-scoped tables (multiple passes for FK ordering)
            #    Repeat until no more deletions needed, handles any FK depth
            remaining = list(tenant_models)
            max_passes = 5
            for pass_num in range(max_passes):
                still_remaining = []
                for model_class in remaining:
                    try:
                        async with self.db.begin_nested():
                            stmt = delete(model_class).where(model_class.tenant_id == tenant.id)
                            await self.db.execute(stmt)
                    except Exception as e:
                        still_remaining.append(model_class)
                        if pass_num == max_passes - 1:
                            logger.warning("Could not clean %s after %d passes: %s", model_class.__name__, max_passes, e)
                remaining = still_remaining
                if not remaining:
                    break

            # 6. Delete patients
            try:
                async with self.db.begin_nested():
                    stmt = delete(models.Patient).where(models.Patient.tenant_id == tenant.id)
                    await self.db.execute(stmt)
            except Exception as e:
                logger.warning("Patient deletion error: %s", e)

            # 7. Delete users
            try:
                async with self.db.begin_nested():
                    stmt = delete(models.User).where(models.User.tenant_id == tenant.id)
                    await self.db.execute(stmt)
            except Exception as e:
                logger.warning("User deletion error: %s", e)

            # 8. Finally, delete the tenant itself
            await self.db.delete(tenant)
            await self.db.commit()
            return True

        except Exception as e:
            await self.db.rollback()
            logger.exception("[PERMANENT DELETE ERROR]", exc_info=True)
            raise e

    async def global_search(self, query: str) -> List[Dict[str, Any]]:
        """Search across all tenants, active users, and admin functions."""
        results: List[Dict[str, Any]] = []
        trimmed = query.strip() if isinstance(query, str) else ""
        if len(trimmed) < 2:
            return results

        q_lower = trimmed.lower()
        name_lower = func.lower(func.coalesce(models.Tenant.name, ""))
        tenant_filters = [
            name_lower.contains(q_lower, autoescape=True),
            func.lower(func.coalesce(models.Tenant.domain, "")).contains(
                q_lower, autoescape=True
            ),
            func.lower(func.coalesce(models.Tenant.contact_phone, "")).contains(
                q_lower, autoescape=True
            ),
            func.lower(func.coalesce(models.Tenant.clinic_phone, "")).contains(
                q_lower, autoescape=True
            ),
        ]
        if trimmed.isdigit():
            tenant_filters.append(models.Tenant.id == int(trimmed))

        tenant_stmt = (
            select(models.Tenant)
            .where(or_(*tenant_filters))
            .order_by(
                case(
                    (name_lower == q_lower, 0),
                    (name_lower.startswith(q_lower, autoescape=True), 1),
                    else_=2,
                ),
                models.Tenant.id.asc(),
            )
            .limit(10)
        )
        tenants = (await self.db.execute(tenant_stmt)).scalars().all()

        for t in tenants:
            domain_label = f"{t.domain}.dentix.com" if t.domain else "portal.dentix.com"
            plan_label = f"خطة {t.plan or 'trial'}"
            archived_suffix = " • مؤرشفة" if t.is_deleted else ""
            results.append(
                {
                    "type": "tenant",
                    "id": t.id,
                    "title": t.name or f"عيادة #{t.id}",
                    "subtitle": f"{domain_label} • {plan_label}{archived_suffix}",
                    "url": f"/admin/tenants?id={t.id}",
                    "icon": "Building2",
                }
            )

        # 2. Search Active Users (Super Admin context)
        username_lower = func.lower(func.coalesce(models.User.username, ""))
        user_stmt = (
            select(models.User)
            .join(models.Tenant, isouter=True)
            .options(joinedload(models.User.tenant))
            .where(models.User.is_deleted == False)  # noqa: E712
            .where(
                or_(
                    username_lower.contains(q_lower, autoescape=True),
                    func.lower(func.coalesce(models.User.email, "")).contains(
                        q_lower, autoescape=True
                    ),
                    func.lower(func.coalesce(models.Tenant.name, "")).contains(
                        q_lower, autoescape=True
                    ),
                )
            )
            .order_by(
                case(
                    (username_lower == q_lower, 0),
                    (username_lower.startswith(q_lower, autoescape=True), 1),
                    else_=2,
                ),
                models.User.id.asc(),
            )
            .limit(10)
        )
        users = (await self.db.execute(user_stmt)).scalars().unique().all()

        for u in users:
            search_token = u.username or u.email or ""
            tenant_name = u.tenant.name if u.tenant else "System"
            email_part = f" • {u.email}" if u.email else ""
            results.append(
                {
                    "type": "user",
                    "id": u.id,
                    "title": search_token,
                    "subtitle": f"{u.role} • {tenant_name}{email_part}",
                    "url": f"/admin/users?search={quote(search_token, safe='')}",
                    "icon": "User",
                }
            )

        # 3. Static Admin Actions (Matching query)
        admin_actions = [
            {
                "title": "إدارة العيادات",
                "url": "/admin/tenants",
                "icon": "Building2",
                "tags": ["tenants", "clinics", "عيادات"],
            },
            {
                "title": "إدارة المستخدمين",
                "url": "/admin/users",
                "icon": "Users",
                "tags": ["users", "staff", "مستخدمين"],
            },
            {
                "title": "التقارير المالية",
                "url": "/admin/finance",
                "icon": "CreditCard",
                "tags": ["finance", "money", "revenue", "مالية"],
            },
            {
                "title": "إحصائيات AI",
                "url": "/ai/stats",
                "icon": "Cpu",
                "tags": ["ai", "stats", "usage", "ذكاء"],
            },
        ]

        for action in admin_actions:
            if (
                any(query.lower() in tag.lower() for tag in action["tags"])
                or query.lower() in action["title"].lower()
            ):
                results.append(
                    {
                        "type": "action",
                        "id": action["url"],
                        "title": action["title"],
                        "subtitle": "إجراء سريع",
                        "url": action["url"],
                        "icon": action["icon"],
                    }
                )

        return results

