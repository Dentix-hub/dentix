"""Test-only deterministic clock with Cairo/Riyadh/London DST helpers (PR-02)."""

from __future__ import annotations

import os
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

_ALLOWED_TEST_ENVS = frozenset({"test", "testing"})


class TestClock:
    """Deterministic UTC clock that refuses activation outside test environments."""

    def __init__(self, initial_utc: datetime) -> None:
        if initial_utc.tzinfo is None:
            initial_utc = initial_utc.replace(tzinfo=timezone.utc)
        self._now_utc = initial_utc.astimezone(timezone.utc)
        self._active = False

    def activate(self) -> "TestClock":
        env = os.getenv("ENVIRONMENT", "").strip().lower()
        if env not in _ALLOWED_TEST_ENVS:
            raise RuntimeError(
                f"TestClock refused activation in non-test ENVIRONMENT={env!r}."
            )
        self._active = True
        return self

    def now_utc(self) -> datetime:
        return self._now_utc

    def set_utc(self, new_utc: datetime) -> datetime:
        if new_utc.tzinfo is None:
            new_utc = new_utc.replace(tzinfo=timezone.utc)
        self._now_utc = new_utc.astimezone(timezone.utc)
        return self._now_utc

    def advance(self, delta: timedelta) -> datetime:
        self._now_utc = self._now_utc + delta
        return self._now_utc

    def local_datetime(self, tz_name: str) -> datetime:
        return self._now_utc.astimezone(ZoneInfo(tz_name))

    def local_date(self, tz_name: str) -> date:
        return self.local_datetime(tz_name).date()

    @staticmethod
    def is_dst_gap(local_naive_dt: datetime, tz_name: str) -> bool:
        """Return True if ``local_naive_dt`` falls in a non-existent spring-forward DST gap."""
        if local_naive_dt.tzinfo is not None:
            local_naive_dt = local_naive_dt.replace(tzinfo=None)
        tz = ZoneInfo(tz_name)
        aware = local_naive_dt.replace(tzinfo=tz)
        roundtrip = aware.astimezone(timezone.utc).astimezone(tz).replace(tzinfo=None)
        return roundtrip != local_naive_dt

    @staticmethod
    def is_ambiguous_fold(local_naive_dt: datetime, tz_name: str) -> bool:
        """Return True if ``local_naive_dt`` occurs twice during a fall-back DST fold."""
        if local_naive_dt.tzinfo is not None:
            local_naive_dt = local_naive_dt.replace(tzinfo=None)
        tz = ZoneInfo(tz_name)
        utc_f0 = local_naive_dt.replace(tzinfo=tz, fold=0).astimezone(timezone.utc)
        utc_f1 = local_naive_dt.replace(tzinfo=tz, fold=1).astimezone(timezone.utc)
        return utc_f0 != utc_f1
