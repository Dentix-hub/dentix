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
