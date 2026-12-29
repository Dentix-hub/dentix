"""QA-08: local cache TTL enforcement and post-commit dashboard invalidation."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.core import cache as cache_module
from backend.core.cache import CacheManager
from backend.services.cache_service import cached, invalidate_dashboard_cache

REPO_ROOT = Path(__file__).resolve().parents[2]

ROUTER_MUTATION_FILES = [
    "backend/routers/expenses.py",
    "backend/routers/patients.py",
    "backend/routers/treatments.py",
]
LAB_SERVICE_FILE = "backend/services/lab_service.py"
LAB_ROUTER_FILE = "backend/routers/laboratories.py"
BILLING_CRUD_FILE = "backend/crud/billing.py"
ACCOUNTING_ROUTER_FILE = "backend/routers/accounting.py"


@pytest.fixture
def clock(monkeypatch):
    """Control time.monotonic only inside the cache module."""
    now = [1000.0]
    monkeypatch.setattr(cache_module, "time", SimpleNamespace(monotonic=lambda: now[0]))
    return now


@pytest.fixture
def local_cm():
    cm = CacheManager()
    cm.use_redis = False
    cm.redis_client = None
    cm.local_cache.clear()
    yield cm
    cm.local_cache.clear()


@pytest.fixture
def global_local_cache(monkeypatch):
    cached_cache = cache_module.cache
    monkeypatch.setattr(cached_cache, "use_redis", False)
    monkeypatch.setattr(cached_cache, "redis_client", None)
    cached_cache.local_cache.clear()
    yield cached_cache
    cached_cache.local_cache.clear()


def test_local_fallback_expires_entries(clock, local_cm):
    local_cm.set("ttl", {"n": 1}, expire=10)

    assert local_cm.get("ttl") == {"n": 1}

    clock[0] += 9.999
    assert local_cm.get("ttl") == {"n": 1}

    clock[0] += 0.001
    assert local_cm.get("ttl") is None
    assert "ttl" not in local_cm.local_cache


@pytest.mark.parametrize("expire", [None, 0, -5])
def test_non_positive_expiry_has_no_deadline(clock, local_cm, expire):
    local_cm.set("forever", "v", expire=expire)

    clock[0] += 10**9

    assert local_cm.get("forever") == "v"
    assert local_cm.local_cache["forever"][0] is None


def test_delete_works_with_ttl_entries(clock, local_cm):
    local_cm.set("gone", "v", expire=10)

    local_cm.delete("gone")

    assert local_cm.get("gone") is None
    assert "gone" not in local_cm.local_cache


def test_prefix_invalidation_clears_dashboard_and_finance(global_local_cache):
    c = global_local_cache
    c.set("dashboard_stats:1:2026-12-15", {"a": 1}, expire=60)
    c.set("finance_stats:1:2026-12-15", {"b": 2}, expire=60)
    c.set("dashboard_stats:2:2026-12-15", {"c": 3}, expire=60)
    c.set("unrelated:1", {"d": 4}, expire=60)

    invalidate_dashboard_cache(1)

    assert c.get("dashboard_stats:1:2026-12-15") is None
    assert c.get("finance_stats:1:2026-12-15") is None
    assert c.get("dashboard_stats:2:2026-12-15") == {"c": 3}
    assert c.get("unrelated:1") == {"d": 4}


def test_cached_decorator_recomputes_after_local_ttl(monkeypatch, clock, global_local_cache):
    monkeypatch.setattr("backend.core.cache_stampede.get_stampede_protection", lambda: None)
    calls = []

    @cached(key_prefix="ttl_decorator", expire=5)
    def compute(value):
        calls.append(value)
        return {"value": value}

    assert compute(1) == {"value": 1}
    assert compute(1) == {"value": 1}
    assert calls == [1]

    clock[0] += 6

    assert compute(1) == {"value": 1}
    assert calls == [1, 1]


@pytest.mark.parametrize("rel_path", ROUTER_MUTATION_FILES)
def test_router_invalidation_immediately_follows_every_commit(rel_path):
    lines = (REPO_ROOT / rel_path).read_text().splitlines()
    commit_indexes = [i for i, line in enumerate(lines) if line.strip() == "await db.commit()"]

    assert commit_indexes, f"{rel_path} has no commit sites to check"
    for index in commit_indexes:
        following = lines[index + 1]
        assert "invalidate_dashboard_cache(" in following, (
            f"{rel_path}:{index + 1}: commit is not followed by dashboard invalidation"
        )


@pytest.mark.parametrize("rel_path", ROUTER_MUTATION_FILES + [BILLING_CRUD_FILE])
def test_every_commit_has_dashboard_invalidation(rel_path):
    source = (REPO_ROOT / rel_path).read_text()
    commits = source.count("await db.commit()")
    invalidations = source.count("invalidate_dashboard_cache(")

    assert commits > 0
    assert invalidations >= commits, (
        f"{rel_path}: {commits} commits but only {invalidations} invalidations"
    )


def test_lab_service_invalidation_immediately_follows_every_commit():
    lines = (REPO_ROOT / LAB_SERVICE_FILE).read_text().splitlines()
    commit_indexes = [i for i, line in enumerate(lines) if line.strip() == "await self.db.commit()"]

    assert commit_indexes, f"{LAB_SERVICE_FILE} has no commit sites to check"
    for index in commit_indexes:
        following = lines[index + 1]
        assert "invalidate_dashboard_cache(" in following, (
            f"{LAB_SERVICE_FILE}:{index + 1}: commit is not followed by dashboard invalidation"
        )


def test_lab_router_delegates_commits_and_invalidates_every_mutation():
    source = (REPO_ROOT / LAB_ROUTER_FILE).read_text()
    assert source.count("await db.commit()") == 0
    mutation_routes = sum(
        source.count(prefix)
        for prefix in ("@router.post(", "@router.put(", "@router.delete(", "@router.patch(")
    )
    invalidations = source.count("invalidate_dashboard_cache(")
    assert mutation_routes > 0
    assert invalidations >= mutation_routes, (
        f"{LAB_ROUTER_FILE}: {mutation_routes} mutation routes but only {invalidations} invalidations"
    )


def test_accounting_router_writes_are_covered_if_present():
    source = (REPO_ROOT / ACCOUNTING_ROUTER_FILE).read_text()
    commits = source.count("await db.commit()")
    invalidations = source.count("invalidate_dashboard_cache(")

    assert commits == 0 or invalidations >= commits


class _FakeRedis:
    """Minimal in-memory Redis fake for cache invalidation/version tests."""

    def __init__(self):
        self.store: dict[str, str] = {}
        self.fail_get_prefix: str | None = None

    def get(self, key: str):
        if self.fail_get_prefix and key.startswith(self.fail_get_prefix):
            raise ConnectionError("redis unavailable")
        return self.store.get(key)

    def setex(self, key: str, expire: int, value: str):
        self.store[key] = value

    def delete(self, key: str):
        self.store.pop(key, None)

    def incr(self, key: str) -> int:
        nxt = int(self.store.get(key, "0")) + 1
        self.store[key] = str(nxt)
        return nxt

    def scan_iter(self, match: str):
        if match.endswith("*"):
            prefix = match[:-1]
            return [k for k in list(self.store.keys()) if k.startswith(prefix)]
        return [match] if match in self.store else []


class _FakeEpochDB:
    """Minimal async DB stub returning per-tenant restore_epoch sequences."""

    def __init__(self, epochs: dict[int, int]):
        self.epochs = dict(epochs)

    async def execute(self, stmt):
        params = stmt.compile().params
        tid = next(iter(params.values()))
        val = self.epochs.get(tid)
        return SimpleNamespace(scalar_one_or_none=lambda: val)


def test_prefix_invalidation_isolates_tenant_1_from_tenant_10(global_local_cache):
    c = global_local_cache
    c.set("dashboard_stats:1:e0:v0:2026-12-15", {"t": 1}, expire=60)
    c.set("finance_stats:1:e0:v0:2026-12-15", {"t": 1}, expire=60)
    c.set("dashboard_stats:1", {"t": 1}, expire=60)
    c.set("finance_stats:1", {"t": 1}, expire=60)
    c.set("dashboard_stats:10:e0:v0:2026-12-15", {"t": 10}, expire=60)
    c.set("finance_stats:10:e0:v0:2026-12-15", {"t": 10}, expire=60)

    invalidate_dashboard_cache(1)

    assert c.get("dashboard_stats:1:e0:v0:2026-12-15") is None
    assert c.get("finance_stats:1:e0:v0:2026-12-15") is None
    assert c.get("dashboard_stats:1") is None
    assert c.get("finance_stats:1") is None
    assert c.get("dashboard_stats:10:e0:v0:2026-12-15") == {"t": 10}
    assert c.get("finance_stats:10:e0:v0:2026-12-15") == {"t": 10}


@pytest.mark.asyncio
async def test_finance_stats_bypasses_local_cache_when_redis_disabled(monkeypatch, global_local_cache):
    from datetime import date
    from decimal import Decimal
    from backend.routers import dashboard as dashboard_router

    totals = [Decimal("1000.00"), Decimal("600.00")]
    calls = 0

    async def _fake_get_financial_stats(db, tenant_id, **kwargs):
        nonlocal calls
        val = totals[calls]
        calls += 1
        return {"total_received": val}

    async def _fake_time_context(db, tenant_id):
        return SimpleNamespace(timezone_name="UTC", business_date=date(2026, 12, 15))

    monkeypatch.setattr(dashboard_router.crud, "get_financial_stats", _fake_get_financial_stats)
    monkeypatch.setattr(dashboard_router, "get_tenant_time_context", _fake_time_context)

    user = SimpleNamespace(
        id=1,
        tenant_id=1,
        role="admin",
        can_view_other_doctors_history=True,
    )
    first = await dashboard_router.get_finance_stats(request=SimpleNamespace(), db=_FakeEpochDB({1: 0}), current_user=user)
    second = await dashboard_router.get_finance_stats(request=SimpleNamespace(), db=_FakeEpochDB({1: 1}), current_user=user)

    assert calls == 2
    assert first["data"]["total_received"] == Decimal("1000.00")
    assert second["data"]["total_received"] == Decimal("600.00")
    assert global_local_cache.local_cache == {}


@pytest.mark.asyncio
async def test_redis_mode_epoch_version_scope_isolation_and_decimal_roundtrip(monkeypatch):
    from decimal import Decimal
    from backend.services.cache_service import (
        _LOCAL_TENANT_CACHE_VERSIONS,
        get_or_compute_tenant_cached,
    )

    fake_redis = _FakeRedis()
    monkeypatch.setattr(cache_module.cache, "use_redis", True)
    monkeypatch.setattr(cache_module.cache, "redis_client", fake_redis)
    _LOCAL_TENANT_CACHE_VERSIONS.pop(1, None)
    _LOCAL_TENANT_CACHE_VERSIONS.pop(10, None)

    db = _FakeEpochDB({1: 0, 10: 0})
    admin_calls = 0

    async def _compute_admin_t1():
        nonlocal admin_calls
        admin_calls += 1
        return {"total_received": Decimal("1000.00") if admin_calls == 1 else Decimal("600.00")}

    # Warm and hit admin scope for tenant 1
    first = await get_or_compute_tenant_cached(
        db,
        cache_instance=cache_module.cache,
        prefix="finance_stats",
        tenant_id=1,
        compute_fn=_compute_admin_t1,
        key_parts=(None, False, "UTC", "2026-12-15"),
    )
    hit = await get_or_compute_tenant_cached(
        db,
        cache_instance=cache_module.cache,
        prefix="finance_stats",
        tenant_id=1,
        compute_fn=_compute_admin_t1,
        key_parts=(None, False, "UTC", "2026-12-15"),
    )
    assert admin_calls == 1
    assert first["total_received"] == Decimal("1000.00")
    assert Decimal(str(hit["total_received"])) == Decimal("1000.00")

    # Restricted doctor scope and tenant 10 MUST NOT collide with tenant 1 admin entry
    doc_val = await get_or_compute_tenant_cached(
        db,
        cache_instance=cache_module.cache,
        prefix="finance_stats",
        tenant_id=1,
        compute_fn=lambda: {"total_received": Decimal("250.00")},
        key_parts=(42, True, "UTC", "2026-12-15"),
    )
    t10_val = await get_or_compute_tenant_cached(
        db,
        cache_instance=cache_module.cache,
        prefix="finance_stats",
        tenant_id=10,
        compute_fn=lambda: {"total_received": Decimal("9999.00")},
        key_parts=(None, False, "UTC", "2026-12-15"),
    )
    assert doc_val["total_received"] == Decimal("250.00")
    assert t10_val["total_received"] == Decimal("9999.00")

    # Invalidate tenant 1 -> bumps Redis version and leaves tenant 10 intact
    invalidate_dashboard_cache(1)
    assert fake_redis.get("dashboard_cache_version:1") == "1"
    assert any(k.startswith("finance_stats:10:") for k in fake_redis.store)
    assert not any(k.startswith("finance_stats:1:") for k in fake_redis.store)

    # Restore epoch bump misses even if old Redis key still exists
    fake_redis.setex("finance_stats:1:e0:v1:None:False:UTC:2026-12-15", 60, '{"total_received": "1000.00"}')
    db.epochs[1] = 1
    after_restore = await get_or_compute_tenant_cached(
        db,
        cache_instance=cache_module.cache,
        prefix="finance_stats",
        tenant_id=1,
        compute_fn=_compute_admin_t1,
        key_parts=(None, False, "UTC", "2026-12-15"),
    )
    assert admin_calls == 2
    assert after_restore["total_received"] == Decimal("600.00")
    assert "finance_stats:1:e1:v1:None:False:UTC:2026-12-15" in fake_redis.store

    # Version read failure fails closed (bypasses cache without raising)
    fake_redis.fail_get_prefix = "dashboard_cache_version:1"
    fail_closed_val = await get_or_compute_tenant_cached(
        db,
        cache_instance=cache_module.cache,
        prefix="finance_stats",
        tenant_id=1,
        compute_fn=lambda: {"total_received": Decimal("777.00")},
        key_parts=(None, False, "UTC", "2026-12-15"),
    )
    assert fail_closed_val["total_received"] == Decimal("777.00")


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["local", "redis"])
async def test_inflight_invalidation_and_restore_prevent_stale_cache_write(monkeypatch, mode):
    from backend.services.cache_service import (
        _LOCAL_TENANT_CACHE_VERSIONS,
        epoch_cache_key,
        get_or_compute_tenant_cached,
    )

    _LOCAL_TENANT_CACHE_VERSIONS.pop(7, None)
    if mode == "redis":
        fake_redis = _FakeRedis()
        monkeypatch.setattr(cache_module.cache, "use_redis", True)
        monkeypatch.setattr(cache_module.cache, "redis_client", fake_redis)
    else:
        monkeypatch.setattr(cache_module.cache, "use_redis", False)
        monkeypatch.setattr(cache_module.cache, "redis_client", None)
        cache_module.cache.local_cache.clear()

    db = _FakeEpochDB({7: 0})

    # 1. In-flight invalidation during compute suppresses cache write.
    async def _compute_with_invalidation():
        invalidate_dashboard_cache(7)
        return {"total_received": "1000.00"}

    stale_res = await get_or_compute_tenant_cached(
        db,
        cache_instance=cache_module.cache,
        prefix="finance_stats",
        tenant_id=7,
        compute_fn=_compute_with_invalidation,
        key_parts=("UTC", "2026-12-15"),
    )
    assert stale_res == {"total_received": "1000.00"}
    assert cache_module.cache.get(epoch_cache_key("finance_stats", 7, 0, "v0", "UTC", "2026-12-15")) is None

    # 2. In-flight restore_epoch bump during compute suppresses cache write.
    async def _compute_with_restore():
        db.epochs[7] = 1
        return {"total_received": "1000.00"}

    stale_restore_res = await get_or_compute_tenant_cached(
        db,
        cache_instance=cache_module.cache,
        prefix="finance_stats",
        tenant_id=7,
        compute_fn=_compute_with_restore,
        key_parts=("UTC", "2026-12-15"),
    )
    assert stale_restore_res == {"total_received": "1000.00"}
    assert cache_module.cache.get(epoch_cache_key("finance_stats", 7, 0, "v1", "UTC", "2026-12-15")) is None
    assert cache_module.cache.get(epoch_cache_key("finance_stats", 7, 1, "v1", "UTC", "2026-12-15")) is None

    # 3. Delayed TOCTOU write to an obsolete (e0, v0) key is ignored by subsequent reads.
    cache_module.cache.set(
        epoch_cache_key("finance_stats", 7, 0, "v0", "UTC", "2026-12-15"),
        {"total_received": "9999.00"},
        expire=60,
    )
    fresh_res = await get_or_compute_tenant_cached(
        db,
        cache_instance=cache_module.cache,
        prefix="finance_stats",
        tenant_id=7,
        compute_fn=lambda: {"total_received": "600.00"},
        key_parts=("UTC", "2026-12-15"),
    )
    assert fresh_res == {"total_received": "600.00"}
