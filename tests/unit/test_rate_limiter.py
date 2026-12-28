"""Unit tests for backend.services.rate_limiter（TODO-C2）。

「爬蟲限流保護」的實作驗證 —
本檔覆蓋 TokenBucket 行為 + RateLimiter registry + A2 _call_board_api 接線。
"""
from __future__ import annotations

import pytest

from backend.services.rate_limiter import (
    RateLimiter,
    TokenBucket,
    get_default_limiter,
    reset_default_limiter,
)


# ── TokenBucket ─────────────────────────────────────────────


def test_bucket_starts_full():
    b = TokenBucket(rate_per_sec=1.0, capacity=3)
    consumed, wait = b.try_consume(now=0.0, tokens=3)
    assert consumed is True
    assert wait == 0.0


def test_bucket_rejects_when_empty():
    b = TokenBucket(rate_per_sec=1.0, capacity=2)
    b.try_consume(now=0.0, tokens=2)  # 耗盡
    consumed, wait = b.try_consume(now=0.0, tokens=1)
    assert consumed is False
    assert wait == pytest.approx(1.0)  # 還要 1 秒才補一個 token


def test_bucket_refills_over_time():
    b = TokenBucket(rate_per_sec=2.0, capacity=4)
    b.try_consume(now=0.0, tokens=4)
    # 過 1 秒應補回 2 個 token
    consumed, wait = b.try_consume(now=1.0, tokens=2)
    assert consumed is True
    assert wait == 0.0


def test_bucket_refill_capped_at_capacity():
    b = TokenBucket(rate_per_sec=10.0, capacity=2)
    b.try_consume(now=0.0, tokens=2)
    # 等很久 → 上限只到 capacity，不會超補
    consumed, wait = b.try_consume(now=1000.0, tokens=2)
    assert consumed is True
    # 再扣 1 個應該不夠了
    consumed2, wait2 = b.try_consume(now=1000.0, tokens=1)
    assert consumed2 is False


def test_bucket_request_exceeds_capacity_raises():
    """要求 token 數 > capacity 視為程式錯誤（永遠拿不到）。"""
    b = TokenBucket(rate_per_sec=1.0, capacity=2)
    with pytest.raises(ValueError):
        b.try_consume(now=0.0, tokens=5)


def test_bucket_invalid_rate_raises():
    with pytest.raises(ValueError):
        TokenBucket(rate_per_sec=0.0, capacity=1)
    with pytest.raises(ValueError):
        TokenBucket(rate_per_sec=-1.0, capacity=1)


def test_bucket_invalid_capacity_raises():
    with pytest.raises(ValueError):
        TokenBucket(rate_per_sec=1.0, capacity=0)


# ── RateLimiter ─────────────────────────────────────────────


class _FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, secs: float) -> None:
        self.now += secs


class _RecordingSleeper:
    def __init__(self, clock: _FakeClock):
        self.clock = clock
        self.calls: list[float] = []

    def __call__(self, secs: float) -> None:
        self.calls.append(secs)
        self.clock.advance(secs)


def test_limiter_unregistered_key_passes_through():
    limiter = RateLimiter()
    consumed, wait = limiter.try_acquire("nonexistent")
    assert consumed is True
    assert wait == 0.0
    # acquire 也應立即返回 0
    assert limiter.acquire("nonexistent") == 0.0


def test_limiter_register_then_consume():
    limiter = RateLimiter()
    limiter.register("svc_a", rate_per_sec=1.0, capacity=2)
    assert limiter.is_registered("svc_a")
    consumed, _ = limiter.try_acquire("svc_a")
    assert consumed is True


def test_limiter_acquire_sleeps_when_empty():
    clock = _FakeClock()
    sleeper = _RecordingSleeper(clock)
    limiter = RateLimiter(clock=clock, sleeper=sleeper)
    limiter.register("svc_a", rate_per_sec=1.0, capacity=1)

    # 第一次拿走 token
    assert limiter.acquire("svc_a") == 0.0
    assert sleeper.calls == []

    # 第二次必須等 1 秒
    waited = limiter.acquire("svc_a")
    assert waited == pytest.approx(1.0)
    assert sleeper.calls == [pytest.approx(1.0)]


def test_limiter_independent_keys_dont_share_bucket():
    limiter = RateLimiter()
    limiter.register("svc_a", rate_per_sec=1.0, capacity=1)
    limiter.register("svc_b", rate_per_sec=1.0, capacity=1)

    assert limiter.try_acquire("svc_a")[0] is True
    # svc_a 用完不影響 svc_b
    assert limiter.try_acquire("svc_b")[0] is True
    # svc_a 第二次應失敗
    assert limiter.try_acquire("svc_a")[0] is False


def test_limiter_register_overwrites_existing_key():
    limiter = RateLimiter()
    limiter.register("svc_a", rate_per_sec=1.0, capacity=1)
    limiter.try_acquire("svc_a")  # 耗盡
    # 重新註冊應重置桶
    limiter.register("svc_a", rate_per_sec=1.0, capacity=5)
    consumed, _ = limiter.try_acquire("svc_a", tokens=5)
    assert consumed is True


# ── 預設 singleton ──────────────────────────────────────────


def test_default_limiter_registers_ttfd_board_policy():
    reset_default_limiter()
    try:
        limiter = get_default_limiter()
        assert limiter.is_registered("ttfd_board")
    finally:
        reset_default_limiter()


def test_default_limiter_is_singleton():
    reset_default_limiter()
    try:
        a = get_default_limiter()
        b = get_default_limiter()
        assert a is b
    finally:
        reset_default_limiter()


# ── A2 _call_board_api 接線 ──────────────────────────────────


def test_a2_call_board_api_acquires_rate_limit_token(monkeypatch):
    """A2._call_board_api 在送出 HTTP 請求前應呼叫 limiter.acquire('ttfd_board')。"""
    from backend.agents import a2_fire_dept_scraper as a2

    acquired_keys: list[str] = []

    class _FakeLimiter:
        def acquire(self, key: str) -> float:
            acquired_keys.append(key)
            return 0.0

    monkeypatch.setattr(a2, "get_default_limiter", lambda: _FakeLimiter())

    class _FakeResp:
        def raise_for_status(self):
            pass
        def json(self):
            return {"disasters": []}

    monkeypatch.setattr(a2.requests, "get", lambda *a, **k: _FakeResp())

    result = a2._call_board_api()
    assert acquired_keys == ["ttfd_board"]
    assert result == {"disasters": []}


def test_a2_call_board_api_logs_wait_when_throttled(monkeypatch, caplog):
    """限流回傳 wait > 0 時應記錄 info log。"""
    from backend.agents import a2_fire_dept_scraper as a2

    class _FakeLimiter:
        def acquire(self, key: str) -> float:
            return 1.5

    monkeypatch.setattr(a2, "get_default_limiter", lambda: _FakeLimiter())

    class _FakeResp:
        def raise_for_status(self):
            pass
        def json(self):
            return {"disasters": []}

    monkeypatch.setattr(a2.requests, "get", lambda *a, **k: _FakeResp())

    import logging
    with caplog.at_level(logging.INFO, logger=a2.logger.name):
        a2._call_board_api()
    assert any("限流等待" in r.message for r in caplog.records)
