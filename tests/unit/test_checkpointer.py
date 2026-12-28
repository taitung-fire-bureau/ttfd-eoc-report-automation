import sqlite3
import sys
from contextlib import contextmanager
from types import ModuleType

import pytest

from langgraph.checkpoint.memory import MemorySaver


def test_memory_mode_returns_memory_saver():
    from backend.graph.checkpointer import create_checkpointer

    checkpointer = create_checkpointer(mode="memory")
    assert isinstance(checkpointer, MemorySaver)


def test_unknown_mode_falls_back_to_memory():
    from backend.graph.checkpointer import create_checkpointer

    checkpointer = create_checkpointer(mode="unknown-mode")
    assert isinstance(checkpointer, MemorySaver)


def test_sqlite_mode_returns_sqlite_saver(monkeypatch, tmp_path):
    from backend.graph.checkpointer import create_checkpointer

    monkeypatch.setenv("LANGGRAPH_SQLITE_PATH", str(tmp_path / "langgraph.sqlite"))
    checkpointer = create_checkpointer(mode="sqlite")

    assert type(checkpointer).__name__ == "SqliteSaver"


def test_sqlite_mode_raises_on_corrupted_database_file(monkeypatch, tmp_path):
    """sqlite checkpoint 檔被寫入垃圾 → setup() 應拋 sqlite3.DatabaseError。

    這紀錄了現況：corrupt 不會被優雅降級為 MemorySaver，會直接讓 caller 看到原始錯誤。
    若日後想 graceful fallback，請改 _create_sqlite_checkpointer 包一層 try/except 並
    更新此測試的期望。
    """
    from backend.graph import checkpointer as checkpointer_module
    from backend.graph.checkpointer import create_checkpointer

    corrupt_path = tmp_path / "corrupt.sqlite"
    corrupt_path.write_bytes(b"this is not a sqlite database")

    # 清掉模組層 cache 避免被其他測試污染
    checkpointer_module._SQLITE_SAVERS.pop(str(corrupt_path), None)
    checkpointer_module._SQLITE_CONNECTIONS.pop(str(corrupt_path), None)

    monkeypatch.setenv("LANGGRAPH_SQLITE_PATH", str(corrupt_path))

    with pytest.raises(sqlite3.DatabaseError):
        create_checkpointer(mode="sqlite")


def test_sqlite_mode_caches_saver_per_path(monkeypatch, tmp_path):
    """同一個 sqlite 路徑應只建立一次 saver；二次呼叫拿到同個 instance。"""
    from backend.graph import checkpointer as checkpointer_module
    from backend.graph.checkpointer import create_checkpointer

    sqlite_path = tmp_path / "langgraph.sqlite"
    checkpointer_module._SQLITE_SAVERS.pop(str(sqlite_path), None)
    checkpointer_module._SQLITE_CONNECTIONS.pop(str(sqlite_path), None)

    monkeypatch.setenv("LANGGRAPH_SQLITE_PATH", str(sqlite_path))

    saver_one = create_checkpointer(mode="sqlite")
    saver_two = create_checkpointer(mode="sqlite")

    assert saver_one is saver_two


def test_postgres_mode_requires_dsn(monkeypatch):
    from backend.graph.checkpointer import create_checkpointer

    monkeypatch.delenv("LANGGRAPH_POSTGRES_DSN", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="LANGGRAPH_POSTGRES_DSN/DATABASE_URL is empty"):
        create_checkpointer(mode="postgres")


def test_postgres_mode_returns_cached_saver(monkeypatch):
    from backend.graph import checkpointer as checkpointer_module

    checkpointer_module._POSTGRES_CONTEXTS.clear()
    checkpointer_module._POSTGRES_SAVERS.clear()

    class FakeSaver:
        def __init__(self):
            self.setup_calls = 0

        def setup(self):
            self.setup_calls += 1

    fake_saver = FakeSaver()

    @contextmanager
    def fake_from_conn_string(conn_string):
        assert conn_string == "postgresql://demo"
        yield fake_saver

    fake_module = ModuleType("langgraph.checkpoint.postgres")
    fake_module.PostgresSaver = type(
        "FakePostgresSaver",
        (),
        {"from_conn_string": staticmethod(fake_from_conn_string)},
    )
    monkeypatch.setitem(sys.modules, "langgraph.checkpoint.postgres", fake_module)

    saver_one = checkpointer_module.create_checkpointer(mode="postgres", db_url="postgresql://demo")
    saver_two = checkpointer_module.create_checkpointer(mode="postgres", db_url="postgresql://demo")

    assert saver_one is fake_saver
    assert saver_two is fake_saver
    assert fake_saver.setup_calls == 1
