"""EMIC A3 縣級備援解析測試（純 dict fixture，不碰網路）。

驗證重點：
- 欄位映射命名陷阱：EMIC folk_*=民間、military_vol_*=民防、military_*=國軍
  （與看板 rescue 表的 folk_p=民防 不同，勿照字面搬）
- 個資邊界：main 區塊只取 rpt_time，姓名/電話不入結果
- 失敗語彙：無臺東列/格式不符/網路失敗一律 None、不 raise
"""
from __future__ import annotations

import json

from backend.services import emic_dispatch


def _a3_payload(city="臺東縣"):
    """仿真 A3 JSON（欄位名照 2026-07-14 巴威備份實測；main 用假個資驗證不外洩）。"""
    return {
        "main": {
            "org_name": "內政部消防署", "rpt_user": "測試姓名",
            "rpt_mobile_phone": "0900-000000",
            "rpt_time": "2026-07-10T06:12:10.0000000+08:00",
        },
        "detail": [
            {"city_name": "臺中市", "fire_staff": "500", "fire_vehicles": "215"},
            {
                "city_name": city,
                "trapped": "1", "rescues": "2", "water_supplies": "3",
                "fire_staff": "17", "fire_vehicles": "8",
                "fire_vol_staff": "4", "fire_vol_vehicles": "5",
                "folk_staff": "6", "folk_vehicles": "7",
                "police_staff": "264", "police_vehicles": "143",
                "police_vol_staff": "9", "police_vol_vehicles": "10",
                "military_vol_staff": "11", "military_vol_vehicles": "12",
                "military_staff": "31", "military_vehicles": "3",
                "ocean_staff": "21", "ocean_vehicles": "13",
            },
        ],
    }


def test_maps_taitung_row_with_unit_name_traps():
    total = emic_dispatch.taitung_total_from_a3(_a3_payload())
    assert total["鄉鎮市"] == "臺東縣（EMIC）"
    assert total["受困人數"] == 1
    assert total["搶救人數"] == 2
    assert total["送水次"] == 3
    assert total["消防人"] == 17 and total["消防車"] == 8
    assert total["義消人"] == 4 and total["義消車"] == 5
    assert total["民間人"] == 6 and total["民間車"] == 7      # folk_* = 民間救難團體
    assert total["警察人"] == 264 and total["警察車"] == 143
    assert total["義警人"] == 9 and total["義警車"] == 10
    assert total["民防人"] == 11 and total["民防車"] == 12    # military_vol_* = 民防
    assert total["國軍人"] == 31 and total["國軍車"] == 3
    assert total["海巡人"] == 21 and total["海巡車"] == 13
    assert total["rpt_time"] == "2026-07-10T06:12:10.0000000+08:00"
    # 個資不外洩：main 的姓名/電話絕不入結果
    assert "測試姓名" not in json.dumps(total, ensure_ascii=False)
    assert "0900" not in json.dumps(total, ensure_ascii=False)


def test_accepts_tai_variant_and_missing_fields_default_zero():
    payload = _a3_payload(city="台東縣")
    payload["detail"][1].pop("ocean_staff")   # 缺欄 → 0
    payload["detail"][1]["trapped"] = "abc"   # 壞值 → 0
    total = emic_dispatch.taitung_total_from_a3(payload)
    assert total is not None
    assert total["海巡人"] == 0
    assert total["受困人數"] == 0


def test_no_taitung_row_returns_none():
    payload = _a3_payload()
    payload["detail"] = [r for r in payload["detail"] if r["city_name"] != "臺東縣"]
    assert emic_dispatch.taitung_total_from_a3(payload) is None


def test_malformed_payload_returns_none():
    assert emic_dispatch.taitung_total_from_a3(None) is None
    assert emic_dispatch.taitung_total_from_a3({}) is None
    assert emic_dispatch.taitung_total_from_a3({"detail": "not-a-list"}) is None


def test_fetch_failure_returns_none(monkeypatch):
    import backend.scripts.emic_opendata_backup as backup

    def _down(url, timeout=60):
        raise OSError("network down")

    monkeypatch.setattr(backup, "fetch", _down)
    assert emic_dispatch.fetch_a3_taitung_total() is None


def test_fetch_non_200_returns_none(monkeypatch):
    import backend.scripts.emic_opendata_backup as backup
    monkeypatch.setattr(backup, "fetch", lambda url, timeout=60: (b"{}", 404, "default"))
    assert emic_dispatch.fetch_a3_taitung_total() is None
