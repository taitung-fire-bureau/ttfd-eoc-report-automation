"""失敗注入測試的共同 fixture（階段 7）。

所有 store 一律導 tmp——開發機 `data/` 底下是真實資料，
`tests/conftest.py` 的護欄會擋，但正確做法是每個測試自己隔離。
"""
from __future__ import annotations

import pytest

from tests.failure_injection._harness import ScenarioRecorder, write_results

_COLLECTED: list[dict] = []


@pytest.fixture
def ledger_db(tmp_path, monkeypatch):
    """報告帳本 + 稽核帳本 + 氣象備援庫，全部導向這次測試專用的 tmp sqlite。"""
    path = tmp_path / "eoc.sqlite"
    monkeypatch.setenv("EOC_SQLITE_PATH", str(path))
    monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(tmp_path / "audit-ledger.json"))
    monkeypatch.setenv("EOC_RUN_LEDGER", "on")   # 情境要驗落帳，一律開
    monkeypatch.delenv("EOC_CWA_FALLBACK", raising=False)
    monkeypatch.delenv("EOC_WEATHER_FALLBACK_MAX_AGE_MIN", raising=False)
    return path


@pytest.fixture
def recorder(request):
    """依測試名稱推出情境代號（`test_s01_...` → `S01`），結束時檢查有沒有漏答。"""
    name = request.node.name
    scenario_id = name.split("_")[1].upper()
    rec = ScenarioRecorder(scenario_id)
    yield rec
    _COLLECTED.extend(rec.finish())


def pytest_sessionfinish(session, exitstatus):
    """把這次跑出來的結論落成 JSONL，供報告產生器讀。

    只有測試全過才寫：紅燈時的半套結果落檔，會讓報告呈現一個沒發生過的成功。
    """
    if exitstatus == 0 and _COLLECTED:
        write_results(_COLLECTED)
