"""
POC Demo runner — 抽出 scripts/demo.py 的業務邏輯（audit §3.10）。

純函式 + 可注入 HTTP client，方便測試與 CLI 重用。
3 個展示：
    1. CWA Rainfall API（O-A0002-001）
    2. CWA Weather API（O-A0001-001）— 風速 / 陣風
    3. TTFD 災情看板爬蟲（HTML 解析）

CLI 入口：backend/scripts/demo.py 只負責 print 樣式 + 流程編排，
業務邏輯（fetch + 解析）全在這裡。
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

CWA_BASE_URL = "https://opendata.cwa.gov.tw/api/v1/rest/datastore"
TTFD_URL = "https://emic.ttfd.gov.tw/dspost/public/"


@dataclass
class StationSnapshot:
    """單一氣象站的 demo 用快照（雨量 + 風速通用）。"""
    name: str
    town: str
    metrics: dict[str, Any] = field(default_factory=dict)


@dataclass
class TtfdRow:
    """看板單筆。"""
    category: str
    department: str
    timestamp: str


# ── HTTP 呼叫（可注入 client 供測試）─────────────────────


def _default_get(url: str, **kwargs) -> Any:
    """預設使用 requests；可替換為 mock 或 httpx。"""
    import requests
    return requests.get(url, **kwargs)


def fetch_cwa_rainfall(
    api_key: str,
    county: str = "臺東縣",
    *,
    get_fn: Callable = _default_get,
    timeout: int = 30,
) -> list[StationSnapshot]:
    """擷取 CWA 雨量站資料並轉為 StationSnapshot list。"""
    url = f"{CWA_BASE_URL}/O-A0002-001"
    params = {"Authorization": api_key, "format": "JSON", "CountyName": county}
    resp = get_fn(url, params=params, timeout=timeout)
    data = resp.json() if callable(getattr(resp, "json", None)) else resp
    stations = data.get("records", {}).get("Station", [])
    return [
        StationSnapshot(
            name=s.get("StationName", "未知"),
            town=s.get("GeoInfo", {}).get("TownName", "未知"),
            metrics={
                "1hr": s.get("RainfallElement", {}).get("Past1hr", {}).get("Precipitation", "N/A"),
                "3hr": s.get("RainfallElement", {}).get("Past3hr", {}).get("Precipitation", "N/A"),
                "24hr": s.get("RainfallElement", {}).get("Past24hr", {}).get("Precipitation", "N/A"),
            },
        )
        for s in stations
    ]


def fetch_cwa_wind(
    api_key: str,
    county: str = "臺東縣",
    *,
    get_fn: Callable = _default_get,
    timeout: int = 30,
) -> list[StationSnapshot]:
    """擷取 CWA 風速資料；只回傳對應 county 的站。"""
    url = f"{CWA_BASE_URL}/O-A0001-001"
    params = {"Authorization": api_key, "format": "JSON", "CountyName": county}
    resp = get_fn(url, params=params, timeout=timeout)
    data = resp.json() if callable(getattr(resp, "json", None)) else resp
    stations = data.get("records", {}).get("Station", [])
    return [
        StationSnapshot(
            name=s.get("StationName", "未知"),
            town=s.get("GeoInfo", {}).get("TownName", "未知"),
            metrics={
                "wind_speed": s.get("WeatherElement", {}).get("WindSpeed", "N/A"),
                "wind_dir": s.get("WeatherElement", {}).get("WindDirection", "N/A"),
                "gust": s.get("WeatherElement", {}).get("GustInfo", {}).get("PeakGustSpeed", "N/A"),
            },
        )
        for s in stations
        if s.get("GeoInfo", {}).get("CountyName") == county
    ]


def fetch_ttfd_board(
    *,
    get_fn: Callable = _default_get,
    timeout: int = 30,
    max_rows: Optional[int] = None,
) -> list[TtfdRow]:
    """擷取 TTFD 災情看板 HTML 並解析為 TtfdRow list。"""
    from bs4 import BeautifulSoup

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0.0.0",
    }
    resp = get_fn(TTFD_URL, headers=headers, timeout=timeout)
    resp.encoding = "utf-8" if hasattr(resp, "encoding") else None
    text = resp.text if hasattr(resp, "text") else str(resp)
    soup = BeautifulSoup(text, "html.parser")

    rows = soup.find_all("tr")
    out: list[TtfdRow] = []
    for row in rows:
        tds = row.find_all("td")
        if len(tds) < 3:
            continue
        category = tds[0].get_text(strip=True)[:20]
        info_text = tds[2].get_text(separator="|", strip=True)
        parts = info_text.split("|")
        timestamp = parts[0] if len(parts) > 0 else "N/A"
        department = parts[1][:28] if len(parts) > 1 else "N/A"
        out.append(TtfdRow(category=category, department=department, timestamp=timestamp))
        if max_rows is not None and len(out) >= max_rows:
            break
    return out


# ── env 讀取輔助 ───────────────────────────────────────────


def get_cwa_api_key() -> Optional[str]:
    """從 .env / 環境變數取 CWA_API_KEY。缺則回 None。"""
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass
    return os.getenv("CWA_API_KEY")
