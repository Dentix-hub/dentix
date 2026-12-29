"""Client contract for the synthetic T021, T022 and T027 HTTP sessions."""

import json

from sqlalchemy import select, text

from backend import models


def confirmation_headers(factory, tenant_id):
    """Pin each confirmation key to its first observed tenant epoch across retries."""
    epochs = {}

    async def attach(request):
        if request.method != "POST" or not request.url.path.endswith("/confirm"):
            return
        if not request.url.path.startswith("/api/v1/ai/actions/"):
            return
        payload = json.loads(request.content)
        key = payload.get("idempotency_key")
        if not key:
            return
        if key not in epochs:
            async with factory() as db:
                await db.execute(
                    text("SELECT set_config('rls.tenant_id', :tid, true)"),
                    {"tid": str(tenant_id)},
                )
                epoch = await db.scalar(
                    select(models.Tenant.restore_epoch).where(models.Tenant.id == tenant_id)
                )
                if epoch is None:
                    raise RuntimeError("Missing synthetic tenant restore epoch")
                epochs[key] = str(epoch)
        request.headers.setdefault("X-Client-Contract-Version", "2")
        request.headers.setdefault("Idempotency-Key", key)
        request.headers.setdefault("X-Tenant-Restore-Epoch", epochs[key])

    return attach
