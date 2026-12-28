"""集中式資料來源政策與可用性判定。

``dashboard/lib/sourcePolicyRegistry.json`` 是前後端共用的單一政策資料；本模組只負責把它轉成
不可變的 Python 查詢介面，並集中實作缺漏、無效、逾時與來源失效四種判定。
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime
from numbers import Real
from pathlib import Path
from typing import Any

from backend.utils.time_utils import TZ_TAIPEI, now_taipei

ROOT = Path(__file__).resolve().parents[2]
REGISTRY_PATH = ROOT / "dashboard" / "lib" / "sourcePolicyRegistry.json"

_VALID_SOURCE_SYSTEMS = frozenset({
    "CWA_API", "TTFD_BOARD_DB", "TTFD_BOARD_TSV", "TTFD_BOARD_WEB",
    "EMIC_A3", "GOOGLE_SHEETS", "WEATHER_STORE", "MANUAL", "DIFF_LOG",
})
_VALID_SOURCE_MODES = frozenset({"primary", "fallback"})


@dataclass(frozen=True)
class SourceCandidate:
    """某資料項的一個候選來源；tuple 中的順序就是嘗試順序。"""

    source_system: str
    source_mode: str
    locator: str
    runtime_id: str
    label: str

    def __post_init__(self) -> None:
        if self.source_system not in _VALID_SOURCE_SYSTEMS:
            raise ValueError(f"未知 source_system：{self.source_system}")
        if self.source_mode not in _VALID_SOURCE_MODES:
            raise ValueError(f"未知 source_mode：{self.source_mode}")


def _load_registry() -> dict[str, Any]:
    with REGISTRY_PATH.open("r", encoding="utf-8") as handle:
        return json.load(handle)


_REGISTRY = _load_registry()
SOURCE_POLICY: dict[str, tuple[SourceCandidate, ...]] = {
    item: tuple(SourceCandidate(**candidate) for candidate in candidates)
    for item, candidates in _REGISTRY["items"].items()
}
ITEM_TTL_MINUTES: dict[str, int] = {
    key: int(value) for key, value in _REGISTRY.get("item_ttl_minutes", {}).items()
}
ITEM_FALLBACK_MAX_AGE_MINUTES: dict[str, int] = {
    key: int(value)
    for key, value in _REGISTRY.get("item_fallback_max_age_minutes", {}).items()
}
ITEM_RULES: dict[str, dict[str, Any]] = dict(_REGISTRY.get("item_rules", {}))
SOURCE_DOWN_STATUSES = frozenset(
    str(value).strip().lower() for value in _REGISTRY.get("source_down_statuses", [])
)


def policy_for(item: str) -> tuple[SourceCandidate, ...]:
    """回傳資料項的候選來源序列；未知資料項明確丟 KeyError。"""
    try:
        return SOURCE_POLICY[item]
    except KeyError as exc:
        raise KeyError(f"未登記的資料項來源政策：{item}") from exc


def primary_of(item: str) -> SourceCandidate:
    """回傳資料項的主來源。"""
    candidates = policy_for(item)
    return next((candidate for candidate in candidates if candidate.source_mode == "primary"), candidates[0])


def fallbacks_of(item: str) -> tuple[SourceCandidate, ...]:
    """依宣告順序回傳資料項的備援來源。"""
    return tuple(candidate for candidate in policy_for(item) if candidate.source_mode == "fallback")


def candidate_for(
    item: str,
    *,
    source_system: str | None = None,
    runtime_id: str | None = None,
) -> SourceCandidate | None:
    """以受控系統名或執行期短名查來源；找不到回 None。"""
    for candidate in policy_for(item):
        if source_system is not None and candidate.source_system == source_system:
            return candidate
        if runtime_id is not None and candidate.runtime_id == runtime_id:
            return candidate
    return None


def resolve_mode(
    item: str,
    *,
    source_system: str | None = None,
    runtime_id: str | None = None,
) -> tuple[str, str | None]:
    """回傳 (source_mode, 預設 fallback_reason)，供採集節點建 SourceDescriptor。

    A1／A2 等 LangGraph 節點不得自行硬寫來源模式；一律以本函式查 registry。
    未登記的資料項或候選明確丟 KeyError——那是設定錯誤，不是可降級的資料問題。
    """
    candidate = candidate_for(item, source_system=source_system, runtime_id=runtime_id)
    if candidate is None:
        raise KeyError(
            f"資料項 {item} 沒有登記此候選來源："
            f"source_system={source_system!r}、runtime_id={runtime_id!r}"
        )
    if candidate.source_mode != "fallback":
        return candidate.source_mode, None
    return candidate.source_mode, (
        f"trigger=policy; item={item}; primary={primary_of(item).label}"
    )


def is_missing(value: Any) -> bool:
    """缺漏：None、空字串、空 list 或空 dict；數值 0 不是缺漏。"""
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, dict)):
        return len(value) == 0
    return False


def _numeric_invalid(value: Any, minimum: float, maximum: float) -> bool:
    if isinstance(value, bool):
        return True
    if isinstance(value, Real):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(value.strip())
        except (TypeError, ValueError):
            return True
    else:
        return True
    return number < minimum or number > maximum


def is_invalid(value: Any, item: str) -> bool:
    """依 registry 的逐項規則判定型別、必要欄與數值合理範圍。"""
    if is_missing(value):
        return False
    rule = ITEM_RULES.get(item)
    if not rule:
        return False

    kind = rule.get("kind")
    if kind == "list_of_objects":
        if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
            return True
        rows = value
    elif kind == "object":
        if not isinstance(value, dict):
            return True
        rows = [value]
    elif kind == "string":
        return not isinstance(value, str)
    else:
        return False

    required = tuple(rule.get("required_fields") or ())
    if required and any(any(is_missing(row.get(field)) for field in required) for row in rows):
        return True

    numeric_fields = tuple(rule.get("numeric_fields") or ())
    if not numeric_fields:
        return False
    minimum = float(rule.get("numeric_min", 0))
    maximum = float(rule.get("numeric_max", float("inf")))
    for row in rows:
        for field in numeric_fields:
            field_value = row.get(field)
            if field_value in (None, ""):
                continue
            if _numeric_invalid(field_value, minimum, maximum):
                return True
    return False


def _as_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    return parsed.replace(tzinfo=TZ_TAIPEI) if parsed.tzinfo is None else parsed


def is_stale(observation_time: Any, item: str, now: datetime | None = None) -> bool:
    """觀測時間超過資料項 TTL 即逾時；缺漏／壞時間交由其他判定處理。"""
    ttl = ITEM_TTL_MINUTES.get(item)
    observed = _as_datetime(observation_time)
    current = _as_datetime(now or now_taipei())
    if ttl is None or observed is None or current is None:
        return False
    return (current - observed).total_seconds() > ttl * 60


def is_source_down(exc_or_status: Any) -> bool:
    """來源失效：連線例外、HTTP 錯誤或共享狀態碼；ValueError 是設定錯誤，非 failover。"""
    if isinstance(exc_or_status, ValueError):
        return False
    if isinstance(exc_or_status, BaseException):
        # board_export 原行為是 ValueError 以外的 DB/查詢例外皆退 TSV。
        return True
    if isinstance(exc_or_status, bool):
        return not exc_or_status
    if isinstance(exc_or_status, int):
        return exc_or_status >= 400
    if isinstance(exc_or_status, str):
        return exc_or_status.strip().lower() in SOURCE_DOWN_STATUSES
    if isinstance(exc_or_status, dict):
        if "ok" in exc_or_status:
            return not bool(exc_or_status.get("ok"))
        if "status" in exc_or_status:
            return is_source_down(exc_or_status.get("status"))
    return False


def emic_dispatch_fallback_enabled() -> bool:
    """EMIC A3 出動人車備援預設開啟；只有明確 off/0/false/no 才關。"""
    value = (os.getenv("EOC_EMIC_DISPATCH_FALLBACK") or "on").strip().lower()
    return value not in {"off", "0", "false", "no"}


# ── 備援資料新鮮度門檻（DEVLOG-059）──────────────────────────
#
# 與 `is_stale()` 是兩把不同的尺，不要混用：
#   - `ITEM_TTL_MINUTES`（雨量／風速 10 分）＝「還算不算即時值」，用來判斷主來源是否逾時。
#   - `ITEM_FALLBACK_MAX_AGE_MINUTES`（暫定 180 分）＝「備援值老到什麼程度就不准自動採信」。
# 備援本來就一定比 TTL 舊，拿 10 分鐘去卡備援等於備援永遠不能用。
#
# 180 分＝一級開設一個報次週期（每 3 小時一報）：超過一個報次週期的觀測值屬於上一報，
# 不應充當本報資料。⚠ 此為**暫定值，待業務單位核定**，見 docs/technical/source_policy.md。
_FALLBACK_MAX_AGE_ENV = "EOC_WEATHER_FALLBACK_MAX_AGE_MIN"


def fallback_max_age_minutes(item: str) -> int | None:
    """回傳資料項的備援新鮮度門檻（分鐘）；未登記回 None（表示不設限）。

    環境變數 `EOC_WEATHER_FALLBACK_MAX_AGE_MIN` 可覆寫（只影響有登記門檻的資料項）；
    非數字或負數一律忽略，退回 registry 值，避免打錯字就把門檻關掉。
    """
    registered = ITEM_FALLBACK_MAX_AGE_MINUTES.get(item)
    if registered is None:
        return None
    override = (os.getenv(_FALLBACK_MAX_AGE_ENV) or "").strip()
    if override:
        try:
            parsed = int(override)
        except ValueError:
            parsed = -1
        if parsed >= 0:
            return parsed
    return registered


def is_fallback_expired(
    observation_time: Any, item: str, now: datetime | None = None
) -> bool:
    """備援觀測是否已超過新鮮度門檻。

    fail-closed：門檻有登記但時間讀不出來（缺漏／壞格式）一律視為過期，
    寧可轉人工也不讓來歷不明的舊值冒充本報資料。
    """
    max_age = fallback_max_age_minutes(item)
    if max_age is None:
        return False
    observed = _as_datetime(observation_time)
    current = _as_datetime(now or now_taipei())
    if observed is None or current is None:
        return True
    return (current - observed).total_seconds() > max_age * 60


def cwa_fallback_enabled() -> bool:
    """CWA 氣象備援預設開啟；只有明確 off/0/false/no 才關（慣例同 EMIC 備援）。"""
    value = (os.getenv("EOC_CWA_FALLBACK") or "on").strip().lower()
    return value not in {"off", "0", "false", "no"}
