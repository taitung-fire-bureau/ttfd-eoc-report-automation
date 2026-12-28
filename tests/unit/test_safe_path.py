"""backend/utils/safe_path.py：外部設定的路徑一律先過字元白名單（與 dashboard/lib/safePath.js 同規則）。"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend.utils.safe_path import env_path, safe_path, sanitize_path_text


@pytest.mark.parametrize("raw", [
    r"C:\Users\User\AppData\Local\Temp\pytest-of-User\pytest-1\test0\tickets.json",
    "/tmp/eoc/workflow-runs.json",
    "/tmp/café/陳𠮷/😀.docx",
    r"\\server\share\一般 中文.docx",
    "  /tmp/a.json  ",
    "   ",
    "data/langgraph.sqlite",
    r"D:\示例 專案\資料\x (1).json",
    "/app/歷年處置報告_依事件/康芮颱風_第03報_20241031-1800_正式版.docx",
    "/app/報告（測試）／全形.docx",
])
def test_valid_paths_are_kept_verbatim(raw):
    assert sanitize_path_text(raw) == raw


def test_control_characters_are_not_silently_trimmed():
    with pytest.raises(ValueError):
        sanitize_path_text("  /tmp/a.json \n")


@pytest.mark.parametrize("raw", [
    "/tmp/a\x00b.json",        # 控制字元
    "/tmp/a\nb.json",          # 換行
    "/tmp/*.json",             # 萬用字元
    "/tmp/a?.json",
    "C:\\a|b",                 # Windows 保留字元
    '/tmp/"a".json',
    "/tmp/<a>.json",
    "/tmp/`id`.json",
    "C:\\data\\a.json:stream",  # 替代資料流
    "data/ab:c.json",          # 非磁碟代號位置的冒號
    "C:\\a:b",                 # 磁碟代號後又出現冒號
    "/tmp/\ud800.json",
    "/tmp/\udfff.json",
    "/tmp/\x85.json",
    "/tmp/\x7f.json",
    "/tmp/\u202e.json",
    "/tmp/\u200b.json",
    "/tmp/\u00ad.json",
    "/tmp/\U000E0001.json",
    "/tmp/\ufffe.json",
    "/tmp/\uffff.json",
    "",
    "/" + "a" * 5000,          # 過長
])
def test_disallowed_input_is_rejected(raw):
    with pytest.raises(ValueError):
        sanitize_path_text(raw, "測試路徑")


def test_error_message_does_not_echo_the_value():
    with pytest.raises(ValueError) as info:
        sanitize_path_text("/tmp/confidential*value")
    assert "confidential" not in str(info.value)


def test_safe_path_returns_path():
    assert safe_path("/tmp/a.json") == Path("/tmp/a.json")


def test_env_path_unset_returns_none_and_spaces_are_preserved(monkeypatch):
    monkeypatch.delenv("EOC_SAFE_PATH_TEST_VAR", raising=False)
    assert env_path("EOC_SAFE_PATH_TEST_VAR") is None
    monkeypatch.setenv("EOC_SAFE_PATH_TEST_VAR", "  ")
    assert env_path("EOC_SAFE_PATH_TEST_VAR") == Path("  ")


def test_env_path_valid_and_invalid(monkeypatch, tmp_path):
    target = tmp_path / "x.json"
    monkeypatch.setenv("EOC_SAFE_PATH_TEST_VAR", str(target))
    assert env_path("EOC_SAFE_PATH_TEST_VAR") == target
    monkeypatch.setenv("EOC_SAFE_PATH_TEST_VAR", str(target) + "|evil")
    with pytest.raises(ValueError, match="EOC_SAFE_PATH_TEST_VAR"):
        env_path("EOC_SAFE_PATH_TEST_VAR")


def test_store_getters_go_through_the_whitelist(monkeypatch, tmp_path):
    """接上白名單的 store 路徑：合法值照用、不合法值當場丟錯而不是悄悄寫到別處。"""
    from backend.services import audit_ledger, db, runtime_persistence

    good = tmp_path / "store.json"
    monkeypatch.setenv("WORKFLOW_RUNTIME_STORE_PATH", str(good))
    monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(good))
    monkeypatch.setenv("EOC_SQLITE_PATH", str(good))
    assert runtime_persistence.get_runtime_store_path() == good
    assert audit_ledger.get_ledger_store_path() == good
    assert db.get_db_path() == good

    monkeypatch.setenv("EOC_SQLITE_PATH", str(good) + "*")
    with pytest.raises(ValueError):
        db.get_db_path()
