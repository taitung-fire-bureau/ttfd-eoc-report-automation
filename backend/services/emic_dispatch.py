"""EMIC A3 出動人車裝備通報表 → 柒章縣級合計備援。

定位（docs/technical/data_source_strategy.md）：出動人車主資料＝看板 DB rescue 表；
本模組僅在看板該事件無任何 rescue 列時，抓 EMIC A3（消防署填、僅中央開設期間存在、
僅縣級總量）供柒章「合計」列使用，16 鄉鎮明細維持 0 並標註來源。

個資邊界：A3 JSON 的 main 區塊含通報人姓名/行動電話——只讀 detail 陣列，
main 不落地、不入 state（rpt_time 通報時間例外，非個資，供標註資料時間）。

失敗語彙：任何錯誤（連不上、404 下架、無臺東列、格式變動）一律回 None、不 raise，
遵循策略文件「EMIC 拉取失敗靜默跳過」。
"""
from __future__ import annotations

import json
from typing import Optional

EMIC_A3_URL = "https://portal2.emic.gov.tw/Pub/ERA2/OpenData/ERA2_A3.json"

# EMIC detail 欄 → composer equipment_dispatch 鍵（同 board_export._rescue_content 輸出）。
# ⚠ 命名陷阱：EMIC folk_*=民間救難團體、military_vol_*=民防（看板 folk_p 才是民防）。
_A3_FIELD_MAP: tuple[tuple[str, str], ...] = (
    ("受困人數", "trapped"),
    ("搶救人數", "rescues"),
    ("送水次", "water_supplies"),
    ("消防人", "fire_staff"), ("消防車", "fire_vehicles"),
    ("義消人", "fire_vol_staff"), ("義消車", "fire_vol_vehicles"),
    ("民間人", "folk_staff"), ("民間車", "folk_vehicles"),
    ("警察人", "police_staff"), ("警察車", "police_vehicles"),
    ("義警人", "police_vol_staff"), ("義警車", "police_vol_vehicles"),
    ("民防人", "military_vol_staff"), ("民防車", "military_vol_vehicles"),
    ("國軍人", "military_staff"), ("國軍車", "military_vehicles"),
    ("海巡人", "ocean_staff"), ("海巡車", "ocean_vehicles"),
)
A3_SOURCE_FIELDS: tuple[str, ...] = tuple(emic_key for _out_key, emic_key in _A3_FIELD_MAP)

_TAITUNG_NAMES = {"臺東縣", "台東縣"}


def _to_int(value) -> int:
    try:
        return int(float(value))
    except (ValueError, TypeError):
        return 0


def taitung_total_from_a3(payload: dict) -> Optional[dict]:
    """A3 JSON（已 parse 的 dict）→ 柒章合計 dict；無臺東列/格式不符回 None。

    回傳鍵：鄉鎮市="臺東縣（EMIC）" ＋ _A3_FIELD_MAP 全部 19 個數字鍵
    ＋ rpt_time（通報時間字串，可能為 None）。
    """
    if not isinstance(payload, dict):
        return None
    detail = payload.get("detail")
    if not isinstance(detail, list):
        return None
    row = next(
        (r for r in detail
         if isinstance(r, dict) and (r.get("city_name") or "").strip() in _TAITUNG_NAMES),
        None,
    )
    if row is None:
        return None
    total = {"鄉鎮市": "臺東縣（EMIC）"}
    for out_key, emic_key in _A3_FIELD_MAP:
        total[out_key] = _to_int(row.get(emic_key))
    # rpt_time 在 main 區塊：只取這一個時間戳，其餘（姓名/電話）不碰。
    main = payload.get("main")
    total["rpt_time"] = (main or {}).get("rpt_time") if isinstance(main, dict) else None
    return total


def fetch_a3_taitung_total(timeout: int = 10) -> Optional[dict]:
    """抓 EMIC A3 並取臺東縣級合計；任何失敗回 None（EMIC 非必要路徑，不 raise）。"""
    try:
        from backend.scripts.emic_opendata_backup import fetch

        data, status, _ssl_mode = fetch(EMIC_A3_URL, timeout=timeout)
        if status != 200:
            return None
        return taitung_total_from_a3(json.loads(data.decode("utf-8-sig")))
    except Exception:
        return None
