"""Resolve archived staff references to current clinic identities."""
from datetime import datetime, timezone

from sqlalchemy import select

from backend import models
from backend.services.tenant_archive import ArchiveError

DISABLED_HISTORICAL_PASSWORD = "!DISABLED_HISTORICAL_ATTRIBUTION!"
HISTORICAL_STAFF_ROLE = "historical_staff"


async def resolve_staff_mapping(
    db,
    tenant_id,
    staff_references,
    *,
    create_historical_placeholders: bool = False,
):
    """Map every archived staff ID to one existing user of the same tenant.

    IDs are accepted only with matching usernames. Otherwise, a unique exact
    case-folded username must resolve; ambiguity or missing data fails closed.
    Credentials and permission fields are never changed for existing users.
    When ``create_historical_placeholders`` is explicitly enabled (cold restore
    of former employees), missing staff entries create disabled, non-login
    attribution rows without active credentials or sessions.
    """
    users = (await db.execute(select(models.User).where(models.User.tenant_id == tenant_id))).scalars().all()
    by_id = {user.id: user for user in users}
    by_name = {}
    for user in users:
        if user.username:
            by_name.setdefault(user.username.casefold(), []).append(user)
    mapping = {}
    used = set()
    for reference in staff_references:
        old_id, username = reference.get('id'), reference.get('username')
        if not isinstance(old_id, int) or isinstance(old_id, bool) or not isinstance(username, str) or not username:
            raise ArchiveError('تعذر مطابقة أحد حسابات العاملين في النسخة الاحتياطية')
        candidates = by_name.get(username.casefold(), [])
        if len(candidates) > 1:
            raise ArchiveError('تعذر مطابقة أحد حسابات العاملين في النسخة الاحتياطية')
        if len(candidates) == 0:
            if not create_historical_placeholders:
                raise ArchiveError('تعذر مطابقة أحد حسابات العاملين في النسخة الاحتياطية')
            if old_id in mapping:
                raise ArchiveError('تحتوي النسخة الاحتياطية على حسابات عاملين مكررة')
            placeholder = models.User(
                tenant_id=tenant_id,
                username=username,
                full_name=reference.get('full_name') or username,
                email=reference.get('email') or f"historical-{tenant_id}-{old_id}@archived.invalid",
                hashed_password=DISABLED_HISTORICAL_PASSWORD,
                role=HISTORICAL_STAFF_ROLE,
                is_active=False,
                is_deleted=True,
                deleted_at=datetime.now(timezone.utc).replace(tzinfo=None),
                active_session_id=None,
                failed_login_attempts=0,
                is_2fa_enabled=False,
                patient_visibility_mode="all_assigned",
                can_view_other_doctors_history=False,
            )
            db.add(placeholder)
            await db.flush()
            mapping[old_id] = placeholder.id
            used.add(placeholder.id)
            by_name.setdefault(username.casefold(), []).append(placeholder)
            continue
        selected = candidates[0]
        by_old_id = by_id.get(old_id)
        if by_old_id is not None and by_old_id.id != selected.id:
            raise ArchiveError('تعذر مطابقة أحد حسابات العاملين في النسخة الاحتياطية')
        if selected.id in used or old_id in mapping:
            raise ArchiveError('تحتوي النسخة الاحتياطية على حسابات عاملين مكررة')
        mapping[old_id] = selected.id
        used.add(selected.id)
    return mapping
