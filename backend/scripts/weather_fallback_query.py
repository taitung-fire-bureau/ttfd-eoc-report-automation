"""氣象備援查詢 CLI（DEVLOG-059）。

給 dashboard `/api/data` 在 CWA 即時取數失敗時 spawn 用——Node 端沒有 sqlite driver，
無法直接讀 `weather_observations`，故沿用 `board_query.py` 既有的
「stdin 一行 JSON → stdout 一行 JSON、exit code 固定 0」契約。

輸入：{"item": "rainfall" | "wind"}
輸出：{"ok": true, "item": ..., "status": "fallback|stale|unavailable",
       "freshness": ..., "stations": [CWA 測站形狀],
       "observationTime": ISO8601|null, "ageMinutes": float|null,
       "maxAgeMinutes": int|null, "reason": str, "warning": str}

本檔是薄殼：所有判定都在 `backend/services/weather_fallback.py`，
與 LangGraph A1 走的是同一段程式，兩條產報路徑不會各判各的。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.utils.public_errors import public_error
from backend.services import weather_fallback  # noqa: E402


def _query(payload: dict) -> dict:
    item = payload.get("item")
    if item not in weather_fallback.ITEM_OBS_TYPE:
        return {"ok": False, 'errorType': 'business', 'errorCode': 'VALIDATION_ERROR', "error": f"未知 item: {item}"}

    outcome = weather_fallback.load_fallback(item)
    return {
        "ok": True,
        "item": outcome.item,
        "status": outcome.status,
        "freshness": outcome.freshness,
        "stations": outcome.stations,
        "observationTime": (
            outcome.observation_time.isoformat() if outcome.observation_time else None
        ),
        "ageMinutes": outcome.age_minutes,
        "maxAgeMinutes": outcome.max_age_minutes,
        "droppedStaleStations": outcome.dropped_stale_stations,
        "reason": outcome.reason,
        "warning": outcome.warning,
    }


def handle(payload: dict) -> dict:
    """處理單筆 JSON 請求；所有錯誤都轉成 ok:false，不丟例外給 Node。"""
    try:
        return _query(payload)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, **public_error(exc)}


def main() -> int:
    """讀 stdin 一行 JSON，寫 stdout 一行 JSON，exit code 固定為 0。"""
    # Windows spawn 下 stdin/stdout 預設 cp950，中文測站名會壞——強制 UTF-8。
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8-sig", errors="replace")
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        payload = json.loads((sys.stdin.readline() or "{}").lstrip("﻿"))
        if not isinstance(payload, dict):
            raise ValueError("輸入必須是 JSON object")
        result = handle(payload)
    except Exception as exc:  # noqa: BLE001
        result = {"ok": False, **public_error(exc)}
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
