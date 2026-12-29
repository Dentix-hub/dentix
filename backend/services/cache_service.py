"""
Cache Service — @cached decorator with Stampede Protection.

Usage:
    @cached(key_prefix="dashboard_stats", expire=60)
    def get_dashboard_stats(request, db, current_user):
        ...

Cache key is built ONLY from serializable kwargs (tenant_id, doctor_id, etc.)
and explicitly skips non-serializable objects (Session, Request, User model).
"""

from functools import wraps
import logging
from sqlalchemy.orm import Session
from sqlalchemy.ext.asyncio import AsyncSession
from backend.core.cache import cache

logger = logging.getLogger("smart_clinic")

_CACHE_METRICS: dict[str, int] = {
    "hits": 0,
    "misses": 0,
    "invalidations": 0,
}
_LOCAL_TENANT_CACHE_VERSIONS: dict[int, int] = {}
_DASHBOARD_VERSION_KEY_PREFIX = "dashboard_cache_version"


def _serialize_for_cache(value):
    if hasattr(value, "model_dump"):
        return value.model_dump()
    if hasattr(value, "dict"):
        return value.dict()
    return value


def _dashboard_version_key(tenant_id: int) -> str:
    return f"{_DASHBOARD_VERSION_KEY_PREFIX}:{int(tenant_id)}"


def get_dashboard_cache_version(tenant_id: int, cache_instance=None) -> int | None:
    """Return the active cache version for a tenant, or None if unavailable (fail-closed)."""
    target = cache if cache_instance is None else cache_instance
    if getattr(target, "use_redis", False) and getattr(target, "redis_client", None) is not None:
        try:
            raw = target.redis_client.get(_dashboard_version_key(tenant_id))
            return 0 if raw is None else int(raw)
        except Exception as e:
            logger.error(f"Failed to read dashboard cache version for tenant {tenant_id}: {e}")
            return None
    return _LOCAL_TENANT_CACHE_VERSIONS.get(int(tenant_id), 0)


def bump_dashboard_cache_version(tenant_id: int, cache_instance=None) -> int | None:
    """Atomically advance the cache version for one tenant before deleting old keys."""
    tid = int(tenant_id)
    _LOCAL_TENANT_CACHE_VERSIONS[tid] = _LOCAL_TENANT_CACHE_VERSIONS.get(tid, 0) + 1
    target = cache if cache_instance is None else cache_instance
    if getattr(target, "use_redis", False) and getattr(target, "redis_client", None) is not None:
        try:
            return int(target.redis_client.incr(_dashboard_version_key(tid)))
        except Exception as e:
            logger.error(f"Failed to bump dashboard cache version for tenant {tid}: {e}")
            return None
    return _LOCAL_TENANT_CACHE_VERSIONS[tid]


def get_cache_metrics() -> dict[str, int]:
    """Return a snapshot of cache hit/miss/invalidation metrics."""
    return dict(_CACHE_METRICS)


def reset_cache_metrics() -> None:
    for key in _CACHE_METRICS:
        _CACHE_METRICS[key] = 0

_SKIP_TYPES = (Session, AsyncSession)
_SKIP_ATTRS = ("scope", "headers", "state")


def _is_serializable_arg(value) -> bool:
    if isinstance(value, _SKIP_TYPES):
        return False
    if any(hasattr(value, attr) for attr in _SKIP_ATTRS):
        return False
    if hasattr(value, "__tablename__"):
        return False
    return True


def _build_cache_key(prefix: str, args: tuple, kwargs: dict) -> str:
    parts = [prefix]
    for arg in args:
        if _is_serializable_arg(arg):
            parts.append(str(arg))
    for key, value in sorted(kwargs.items()):
        if _is_serializable_arg(value):
            parts.append(f"{key}={value}")
    return ":".join(parts)


def cached(key_prefix: str, expire: int = 300):
    def decorator(func):
        import inspect

        if inspect.iscoroutinefunction(func):
            @wraps(func)
            async def async_wrapper(*args, **kwargs):
                cache_key = _build_cache_key(key_prefix, args, kwargs)
                from backend.core.cache_stampede import get_stampede_protection
                protection = get_stampede_protection()
                if protection:
                    return await protection.get_or_compute_async(
                        cache_key=cache_key,
                        compute_func=lambda: func(*args, **kwargs),
                        cache_instance=cache,
                        expire=expire,
                    )
                cached_val = cache.get(cache_key)
                if cached_val is not None:
                    return cached_val
                result = await func(*args, **kwargs)
                if hasattr(result, "model_dump"):
                    val_to_cache = result.model_dump()
                elif hasattr(result, "dict"):
                    val_to_cache = result.dict()
                else:
                    val_to_cache = result
                try:
                    cache.set(cache_key, val_to_cache, expire=expire)
                except Exception as e:
                    logger.error(f"Failed to cache {cache_key}: {e}")
                return result
            return async_wrapper
        else:
            @wraps(func)
            def wrapper(*args, **kwargs):
                cache_key = _build_cache_key(key_prefix, args, kwargs)
                from backend.core.cache_stampede import get_stampede_protection
                protection = get_stampede_protection()
                if protection:
                    return protection.get_or_compute(
                        cache_key=cache_key,
                        compute_func=lambda: func(*args, **kwargs),
                        cache_instance=cache,
                        expire=expire,
                    )
                cached_val = cache.get(cache_key)
                if cached_val is not None:
                    return cached_val
                result = func(*args, **kwargs)
                if hasattr(result, "model_dump"):
                    val_to_cache = result.model_dump()
                elif hasattr(result, "dict"):
                    val_to_cache = result.dict()
                else:
                    val_to_cache = result
                try:
                    cache.set(cache_key, val_to_cache, expire=expire)
                except Exception as e:
                    logger.error(f"Failed to cache {cache_key}: {e}")
                return result
            return wrapper
    return decorator


def _delete_prefix(prefix: str) -> None:
    if cache.use_redis and cache.redis_client:
        for key in cache.redis_client.scan_iter(match=f"{prefix}*"):
            cache.redis_client.delete(key)
    else:
        keys_to_delete = [k for k in cache.local_cache.keys() if k.startswith(prefix)]
        for key in keys_to_delete:
            del cache.local_cache[key]


def _delete_tenant_prefix(prefix: str, tenant_id: int) -> None:
    exact = f"{prefix}:{int(tenant_id)}"
    scoped = f"{exact}:"
    if cache.use_redis and cache.redis_client:
        cache.redis_client.delete(exact)
        for key in cache.redis_client.scan_iter(match=f"{scoped}*"):
            cache.redis_client.delete(key)
    else:
        keys_to_delete = [
            k for k in list(cache.local_cache.keys()) if k == exact or k.startswith(scoped)
        ]
        for key in keys_to_delete:
            del cache.local_cache[key]


def invalidate_dashboard_cache(tenant_id: int):
    """Invalidate both dashboard and finance caches for one tenant.

    Business-date and timezone are part of the cache identity, so we bump the
    tenant cache version first (preventing in-flight stale writes from landing
    on the active key) and then clear tenant-scoped dashboard/finance entries.
    """
    try:
        _CACHE_METRICS["invalidations"] += 1
        bump_dashboard_cache_version(tenant_id)
        _delete_tenant_prefix("dashboard_stats", tenant_id)
        _delete_tenant_prefix("finance_stats", tenant_id)
    except Exception as e:
        logger.error(f"Failed to invalidate dashboard/finance cache for tenant {tenant_id}: {e}")


def epoch_cache_key(prefix: str, tenant_id: int, restore_epoch: int, *parts: object) -> str:
    """Build a restore-epoch-scoped cache key safe across independent workers (PR-19 / T-063)."""
    tail = ":".join(str(p) for p in parts)
    base = f"{prefix}:{int(tenant_id)}:e{int(restore_epoch)}"
    return f"{base}:{tail}" if tail else base


async def _read_tenant_restore_epoch(db: AsyncSession, tenant_id: int) -> int | None:
    from sqlalchemy import select
    from backend import models

    raw = (
        await db.execute(
            select(models.Tenant.restore_epoch).where(models.Tenant.id == tenant_id)
        )
    ).scalar_one_or_none()
    return None if raw is None else int(raw)


async def get_or_compute_tenant_cached(
    db: AsyncSession,
    *,
    cache_instance,
    prefix: str,
    tenant_id: int,
    compute_fn,
    expire: int = 60,
    key_parts: tuple[object, ...] = (),
):
    """Read/populate a worker-local or shared cache keyed by ``restore_epoch`` and cache version.

    When another worker executes a restore and increments ``restore_epoch``,
    or when a financial mutation/invalidation bumps the tenant cache version,
    this worker automatically misses the stale entry and recomputes fresh state.
    In-flight computations whose epoch or cache version changed before completion
    do not write stale results back to the cache.
    """
    import inspect

    epoch_before = await _read_tenant_restore_epoch(db, tenant_id)
    version_before = get_dashboard_cache_version(tenant_id, cache_instance=cache_instance)
    if epoch_before is None or version_before is None:
        _CACHE_METRICS["misses"] += 1
        result = compute_fn()
        if inspect.isawaitable(result):
            result = await result
        return result

    key = epoch_cache_key(prefix, tenant_id, epoch_before, f"v{version_before}", *key_parts)
    cached_val = cache_instance.get(key)
    if cached_val is not None:
        _CACHE_METRICS["hits"] += 1
        return cached_val

    _CACHE_METRICS["misses"] += 1
    result = compute_fn()
    if inspect.isawaitable(result):
        result = await result

    version_after = get_dashboard_cache_version(tenant_id, cache_instance=cache_instance)
    epoch_after = await _read_tenant_restore_epoch(db, tenant_id)
    if version_after == version_before and epoch_after == epoch_before:
        try:
            cache_instance.set(key, _serialize_for_cache(result), expire=expire)
        except Exception as e:
            logger.error(f"Failed to cache {key}: {e}")
    return result
