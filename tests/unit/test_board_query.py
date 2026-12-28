from __future__ import annotations

import io
import json
import secrets
import sys
import types
from datetime import datetime as dt

from backend.scripts import board_query
from backend.services import board_export as be


def _db_url(host: str, port: int | None = None, *, user: str = "db_reader") -> str:
    """測試用連線字串：帳密在執行期才組出來，原始碼不留任何寫死的連線密碼。"""
    netloc = f"{user}:{secrets.token_hex(4)}@{host}" + (f":{port}" if port else "")
    return "://".join(["mysql", netloc]) + "/dspost"


TABLES = {
    "eventheader": [
        # 故意讓 addtime 順序（26 較新）與 id 順序（27 較大）相反，驗證排序鍵是建立時間非流水號。
        {"id": "27", "title": "山陀兒颱風災害應變中心", "addtime": "2024-09-30 17:00:00"},
        {"id": "26", "title": "測試事件", "addtime": "2024-11-05 09:00:00"},
        {"id": "25", "title": "無建立時間事件"},
    ],
    "statusheader": [
        {
            "id": "101",
            "title": "第一報-08時",
            "eventheader_id": "27",
            "indate": "2024-10-01 08:10:00",
        },
        {
            "id": "102",
            "title": "第二報-11時",
            "eventheader_id": "27",
            "indate": "2024-10-01 11:15:00",
        },
    ],
}


def _fake_load_tables(*, calls: list[list[str] | None]):
    def _load_tables_with_fallback(db_url=None, export_dir=be.DEFAULT_EXPORT_DIR, *, only=None):
        calls.append(only)
        tables = TABLES if only is None else {name: TABLES[name] for name in only}
        return tables, {"source_used": "fake", "fallback_reason": None}

    return _load_tables_with_fallback


def _run_cli(monkeypatch, capsys, payload: dict) -> dict:
    monkeypatch.setenv("EOC_BOARD_DB_URL", _db_url("127.0.0.1", user="u"))
    raw = json.dumps(payload, ensure_ascii=False) + "\n"
    monkeypatch.setattr(sys, "stdin", io.StringIO(raw))
    assert board_query.main() == 0
    return json.loads(capsys.readouterr().out)


def test_events_returns_sorted_events_and_source(monkeypatch, capsys):
    calls: list[list[str] | None] = []
    monkeypatch.setattr(board_query, "load_tables_with_fallback", _fake_load_tables(calls=calls))

    out = _run_cli(monkeypatch, capsys, {"action": "events"})

    assert out["ok"] is True
    assert out["events"] == [
        {"id": 26, "title": "測試事件", "addtime": "2024-11-05 09:00:00"},
        {"id": 27, "title": "山陀兒颱風災害應變中心", "addtime": "2024-09-30 17:00:00"},
        {"id": 25, "title": "無建立時間事件", "addtime": None},
    ]
    assert out["source_used"] == "fake"
    assert calls == [["eventheader"]]


def test_seqs_returns_event_report_sequences(monkeypatch, capsys):
    calls: list[list[str] | None] = []
    monkeypatch.setattr(board_query, "load_tables_with_fallback", _fake_load_tables(calls=calls))

    out = _run_cli(monkeypatch, capsys, {"action": "seqs", "event": "山陀兒"})

    assert out["ok"] is True
    assert out["seqs"] == [
        {"seq": 1, "cutoff": "2024-10-01T08:00:00+08:00"},
        {"seq": 2, "cutoff": "2024-10-01T11:00:00+08:00"},
    ]
    assert out["source_used"] == "fake"
    assert calls == [["eventheader", "statusheader"]]


def test_generate_returns_markdown_and_paths(monkeypatch, capsys, tmp_path):
    calls: list[list[str] | None] = []
    monkeypatch.setattr(board_query, "load_tables_with_fallback", _fake_load_tables(calls=calls))

    from backend.scripts import board_replay_generate

    state_path = tmp_path / "state.json"
    md_path = tmp_path / "seq_21.md"
    md_path.write_text("# 測試md", encoding="utf-8")
    seen: dict = {}

    def _generate(tables, event, seq, *, dedup_latest=True, docx=False,
                  draft_watermark=False, source_label=None, live_dispatch_sheet=False,
                  output_dir=None, state_dir=None, workflow_run_id=None):
        assert output_dir.name == workflow_run_id
        assert state_dir.parent == output_dir
        seen.update({"tables": tables, "event": event, "seq": seq, "docx": docx,
                     "draft_watermark": draft_watermark, "source_label": source_label,
                     "live_dispatch_sheet": live_dispatch_sheet})
        return state_path, md_path, None

    monkeypatch.setattr(board_replay_generate, "generate", _generate)

    out = _run_cli(
        monkeypatch,
        capsys,
        {"action": "generate", "event": "山陀兒", "seq": 21, "docx": True},
    )

    assert out["ok"] is True
    assert out["md"] == "# 測試md"
    assert out["md_path"] == str(md_path)
    assert out["docx_path"] is None
    assert out["source_used"] == "fake"
    assert out["fallback_reason"] is None
    assert calls == [None]
    assert seen["event"] == "山陀兒"
    assert seen["live_dispatch_sheet"] is True
    # code review H-05：這條路徑不經人工核可，一律以草稿身分輸出（浮水印＋隔離目錄）。
    assert seen["draft_watermark"] is True
    assert out["draft"] is True
    assert seen["seq"] == 21
    assert seen["docx"] is True
    # 來源標籤要傳下去，否則 `_build_docx_name` 整段不生效，檔名會退回
    # `未核可草稿_seq_NN.docx`——同一事件只差兩位數字、跨事件完全同名。
    assert seen["source_label"].startswith("離線快照_")


def test_unknown_action_returns_not_ok(capsys, monkeypatch):
    out = _run_cli(monkeypatch, capsys, {"action": "missing"})

    assert out["ok"] is False
    assert "未知 action" in out["error"]


def test_load_tables_from_db_only_selects_requested_table(monkeypatch):
    captured: dict = {}
    executed: list[str] = []

    class _Cursor:
        description = (("id",), ("addtime",), ("note",))

        def execute(self, sql):
            executed.append(sql)

        def fetchall(self):
            return [(27, dt(2024, 9, 29, 22, 7, 7), None)]

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    class _Conn:
        def cursor(self):
            return _Cursor()

        def close(self):
            pass

    fake = types.ModuleType("pymysql")

    def _connect(**kwargs):
        captured.update(kwargs)
        return _Conn()

    fake.connect = _connect
    monkeypatch.setitem(sys.modules, "pymysql", fake)

    url = _db_url("10.0.0.9", 13306)
    out = be.load_tables_from_db(url, only=["eventheader"])

    assert executed == ["SELECT * FROM `eventheader`"]
    assert set(out) == {"eventheader"}
    assert out["eventheader"][0] == {"id": "27", "addtime": "2024-09-29 22:07:07", "note": None}
    assert captured["database"] == "dspost"

    executed.clear()
    out = be.load_tables_from_db(url)
    assert len(executed) == len(be._TABLES)
    assert set(out) == set(be._TABLES)

def test_generate_keeps_chapter_evidence_separate_from_draft_approval(monkeypatch, tmp_path):
    from backend.scripts import board_replay_generate
    from backend.services import chapter_review
    body = '# 草稿\n## 災情簡要\n待命。'
    md = tmp_path / 'draft.md'
    md.write_text(body, encoding='utf-8')
    monkeypatch.setattr(board_query, '_load_tables', lambda: ({}, {'source_used': 'test'}))
    monkeypatch.setattr(board_replay_generate, 'generate', lambda *a, **k: (tmp_path/'state.json', md, None))
    seen = []
    def review(text):
        seen.append(text)
        return {'status': 'unavailable', 'reason': '模型未回應', 'chapters': []}
    monkeypatch.setattr(chapter_review, 'review_chapters', review)
    payload = {'event': '測試', 'seq': 1, 'chapter_review': True}
    first, second = board_query._generate(payload), board_query._generate(payload)
    assert first['ok'] and first['draft'] and first['chapter_review']['status'] == 'unavailable'
    assert first['review_id'] != second['review_id']
    assert seen == [body, body]
    saved = json.loads((tmp_path/'chapter-reviews'/f"{first['review_id']}.json").read_text(encoding='utf-8'))
    assert saved['body'] == body and saved['draft'] is True
    assert saved['chapter_review'] == first['chapter_review']
    assert md.read_text(encoding='utf-8') == body
