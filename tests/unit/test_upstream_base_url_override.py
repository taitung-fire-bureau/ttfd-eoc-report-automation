"""上游網址的環境變數覆寫：**只在明確設值時**生效。

失敗情境 E2E 需要把 CWA／EMIC 指到本機假上游，所以兩處寫死的網址改成可覆寫。
但這種開關最危險的失效方式不是「覆寫不了」，而是**少設一個變數就靜靜地不去打
真的來源**——正式環境不會有人發現，因為畫面照樣出得來。

所以這裡驗的是兩個方向：未設／空字串一律回正式網址；明確設值才覆寫。
"""
from __future__ import annotations

import importlib
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DATA_API = ROOT / "dashboard" / "pages" / "api" / "data.js"

OFFICIAL_CWA = "https://opendata.cwa.gov.tw/api/v1/rest/datastore"
OFFICIAL_EMIC = "https://portal2.emic.gov.tw/Pub"


def _reload_emic(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("EMIC_OPENDATA_BASE", raising=False)
    else:
        monkeypatch.setenv("EMIC_OPENDATA_BASE", value)
    module = importlib.import_module("backend.scripts.emic_opendata_backup")
    return importlib.reload(module)


@pytest.mark.parametrize("value", [None, "", "   "])
def test_emic_falls_back_to_the_official_url_when_unset(monkeypatch, value):
    module = _reload_emic(monkeypatch, value)
    assert module.EMIC_OPENDATA_BASE == OFFICIAL_EMIC
    assert all(
        target["url"].startswith(OFFICIAL_EMIC)
        for target in module.TARGETS
        if "portal2.emic" in target["url"] or target["url"].startswith(OFFICIAL_EMIC)
    )


def test_emic_uses_the_override_when_explicitly_set(monkeypatch):
    module = _reload_emic(monkeypatch, "http://127.0.0.1:9911/fake/")
    assert module.EMIC_OPENDATA_BASE == "http://127.0.0.1:9911/fake"
    a3 = [t for t in module.TARGETS if t["filename"] == "ERA2_A3.json"]
    assert a3, "ERA2_A3 目標不見了"
    assert a3[0]["url"] == "http://127.0.0.1:9911/fake/ERA2/OpenData/ERA2_A3.json"


def test_emic_module_is_restored_for_other_tests(monkeypatch):
    """reload 過的模組要留在正式網址狀態，免得污染同一輪的其他測試。"""
    module = _reload_emic(monkeypatch, None)
    assert module.EMIC_OPENDATA_BASE == OFFICIAL_EMIC


def test_cwa_base_url_keeps_the_official_url_as_the_fallback():
    """`data.js` 是 Node 側，這裡以原始碼斷言覆寫的形狀（未設時 falsy → 用正式網址）。

    不去起一個 Next server 只為了驗一個常數；要驗的是「有沒有留下 fallback」，
    那是讀得出來的事實。
    """
    source = DATA_API.read_text(encoding="utf-8")
    match = re.search(
        r"const CWA_BASE_URL\s*=\s*(.+?);", source, re.S,
    )
    assert match, "找不到 CWA_BASE_URL 定義"
    expr = match.group(1)
    assert "process.env.CWA_BASE_URL" in expr, "CWA_BASE_URL 沒有做成可覆寫"
    assert OFFICIAL_CWA in expr, "覆寫沒有留下正式網址作為 fallback"
