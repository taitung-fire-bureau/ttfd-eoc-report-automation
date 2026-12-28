"""
Rate Limiter — token bucket 限流服務（TODO-C2）。

目的：爬蟲限流保護。

設計意圖：
- A2 看板採集每 3 小時跑一次（emergency 一級 / 二級分別 3hr / 6hr），
  正常情況下根本碰不到限流；但下面三種情境可能短時間打爆 TTFD 端點：
  1. 重試 burst（fetch_with_retry 3 次間隔 5 秒，若 wait_seconds 被誤設為 0）
  2. 多個 workflow run 平行執行（dashboard 一次起多個事件）
  3. 開發 / 測試環境連續打同一 endpoint

設計選擇：
- **token bucket**：sustained rate + 短時 burst 允許
- **per-key registry**：每個 host / endpoint 各一個 bucket，不互相干擾
- **可注入 clock / sleeper**：測試時不要真的 sleep
- **未註冊 key → pass through**：服務本身不擋 — 沒有對該 key 註冊政策就視同無限流

非阻塞 API（`try_acquire`）回傳 (consumed, wait_seconds) 供 caller 決定要不要 sleep。
阻塞 API（`acquire`）內部 sleep 後再試一次（保證成功）。
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

logger = logging.getLogger(__name__)


# ── TokenBucket ─────────────────────────────────────────────


@dataclass
class TokenBucket:
    """單一 token bucket — 控制 sustained rate（per sec）+ 短時 burst（capacity）。

    Args:
        rate_per_sec: 每秒補充 tokens 速率（可小於 1，例如 0.5 = 每 2 秒一個 token）
        capacity: 桶容量上限（同時允許的 burst 大小）
    """
    rate_per_sec: float
    capacity: int
    _tokens: float = field(init=False)
    _last_refill: Optional[float] = field(init=False, default=None)

    def __post_init__(self) -> None:
        if self.rate_per_sec <= 0:
            raise ValueError(f"rate_per_sec 必須 > 0，得到 {self.rate_per_sec}")
        if self.capacity <= 0:
            raise ValueError(f"capacity 必須 > 0，得到 {self.capacity}")
        self._tokens = float(self.capacity)

    def _refill(self, now: float) -> None:
        if self._last_refill is None:
            self._last_refill = now
            return
        elapsed = max(0.0, now - self._last_refill)
        if elapsed == 0.0:
            return
        self._tokens = min(float(self.capacity), self._tokens + elapsed * self.rate_per_sec)
        self._last_refill = now

    def try_consume(self, now: float, tokens: int = 1) -> tuple[bool, float]:
        """嘗試消耗 tokens。

        Returns:
            (consumed, wait_seconds)
            - consumed=True：已扣 tokens，wait_seconds=0.0
            - consumed=False：不足，wait_seconds 為「補滿到可消耗」所需秒數

        Raises:
            ValueError: tokens 大於 capacity 時（永遠拿不到 — 屬程式設計錯誤）
        """
        if tokens > self.capacity:
            raise ValueError(
                f"請求 tokens={tokens} 超過 capacity={self.capacity}，永遠無法滿足"
            )
        self._refill(now)
        if self._tokens >= tokens:
            self._tokens -= tokens
            return (True, 0.0)
        deficit = tokens - self._tokens
        wait = deficit / self.rate_per_sec
        return (False, wait)


# ── RateLimiter registry ────────────────────────────────────


class RateLimiter:
    """多 key 的 rate limiter 註冊表。

    Args:
        clock: 取得當下時間（單位：秒），預設 `time.monotonic`
        sleeper: 阻塞 wait 函式，預設 `time.sleep`
    """

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self._buckets: dict[str, TokenBucket] = {}
        self._clock = clock
        self._sleep = sleeper

    def register(self, key: str, rate_per_sec: float, capacity: int) -> None:
        """登記一個限流政策；若 key 已存在會覆寫。"""
        self._buckets[key] = TokenBucket(rate_per_sec=rate_per_sec, capacity=capacity)

    def is_registered(self, key: str) -> bool:
        return key in self._buckets

    def try_acquire(self, key: str, tokens: int = 1) -> tuple[bool, float]:
        """非阻塞版：嘗試取得 tokens；未註冊的 key 直接 (True, 0.0)。"""
        bucket = self._buckets.get(key)
        if bucket is None:
            return (True, 0.0)
        return bucket.try_consume(self._clock(), tokens)

    def acquire(self, key: str, tokens: int = 1) -> float:
        """阻塞版：直到拿到 tokens 才返回；回傳實際等待秒數。

        未註冊的 key 立即返回 0.0（不限流）。
        """
        bucket = self._buckets.get(key)
        if bucket is None:
            return 0.0
        consumed, wait = bucket.try_consume(self._clock(), tokens)
        if consumed:
            return 0.0
        # sleep 預估的不足量，再強制 consume 一次（refill 後保證可拿）
        self._sleep(wait)
        bucket._refill(self._clock())
        # 強制扣（不再回頭看）— 保證 acquire 不會 spin
        bucket._tokens = max(0.0, bucket._tokens - tokens)
        return wait


# ── 預設 singleton + A2 政策 ────────────────────────────────


_default_limiter: Optional[RateLimiter] = None


def get_default_limiter() -> RateLimiter:
    """取得 process 級單例 limiter；首次呼叫會自動載入 settings 政策。"""
    global _default_limiter
    if _default_limiter is None:
        _default_limiter = RateLimiter()
        _register_default_policies(_default_limiter)
    return _default_limiter


def _register_default_policies(limiter: RateLimiter) -> None:
    """從 settings 讀取預設 host 政策。延遲匯入避免 settings 副作用。"""
    from backend.config import settings

    rate = getattr(settings, "A2_RATE_LIMIT_PER_SEC", 0.5)
    burst = getattr(settings, "A2_RATE_LIMIT_BURST", 3)
    limiter.register("ttfd_board", rate_per_sec=rate, capacity=burst)
    logger.debug(
        f"[rate_limiter] 預設政策已註冊：ttfd_board rate={rate}/s burst={burst}"
    )


def reset_default_limiter() -> None:
    """重置 singleton（測試用）。"""
    global _default_limiter
    _default_limiter = None
