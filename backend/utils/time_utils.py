"""
時間工具集中模組（audit §3.9）。

集中散在各 service / agent 重複的 TZ_TAIPEI / now_taipei / ISO 格式化邏輯，
避免 drift（例如有些檔不小心用 UTC 或 timezone-naive datetime）。

使用方式：
    from backend.utils.time_utils import TZ_TAIPEI, now_taipei, to_iso8601, parse_iso8601
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

# 台灣時區 — 整個專案唯一的 8 小時 timezone 物件
TZ_TAIPEI = timezone(timedelta(hours=8))


def now_taipei() -> datetime:
    """取得當前台北時間（timezone-aware）。"""
    return datetime.now(TZ_TAIPEI)


def to_iso8601(dt: datetime) -> str:
    """轉換為 ISO 8601 字串（保留時區）。"""
    return dt.isoformat()


def parse_iso8601(s: str) -> datetime:
    """解析 ISO 8601 字串為 datetime（保留 / 不補時區）。"""
    return datetime.fromisoformat(s)


def ensure_taipei(dt: datetime) -> datetime:
    """把沒有時區的 datetime 視為台北時間補上時區；已有時區的原樣回傳。

    用在「要拿兩個時間相比」的地方。Python 不允許 naive 與 aware 的 datetime
    相比（會丟 `TypeError`），而本專案的時間來源混了兩種：看板 DB 與部分
    CWA 欄位給的是**不帶時區的本地時間**，系統自己寫的則一律帶 +08:00。
    兩者相比前先過這一手，才不會把「格式不同」誤判成「時間有問題」。

    補台北而不是 UTC：這些不帶時區的字串就是本地時間，當成 UTC 會平白位移 8 小時。
    """
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=TZ_TAIPEI)


def now_iso() -> str:
    """快捷：當下台北時間的 ISO 8601 字串。"""
    return now_taipei().isoformat()


def compute_data_lag_minutes(obs_time: datetime, col_time: datetime) -> float:
    """計算 Data Lag（分鐘）— col_time - obs_time。

    若 col < obs（系統時鐘異常）回負值，由呼叫端決定是否觸發 E003。
    """
    delta = col_time - obs_time
    return round(delta.total_seconds() / 60, 2)
