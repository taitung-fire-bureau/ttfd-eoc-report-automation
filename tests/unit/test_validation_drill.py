"""平行演練編排（`backend/services/validation_drill.py`）單元測試（階段 10）。

本階段最重要的規則是**人工組的操作與時間不得由 AI 模擬或代填**。這條規則靠
`parse_manual_record()` 的失敗路徑實作，所以失敗路徑在這裡是主角，不是配角：
一個「沒填時間就默默給個預設值」的分支，會讓整場演練的耗時數字變成編的，
而正向測試永遠測不出來。
"""
from __future__ import annotations

import pytest

from backend.services import parallel_validation as pv
from backend.services import validation_drill as vd
from tests.support import synthetic_board


@pytest.fixture()
def db_path(tmp_path):
    return tmp_path / "validation.sqlite"


@pytest.fixture()
def export_dir(tmp_path):
    return synthetic_board.write_export_dir(tmp_path / "board_export_src")


def _prepare(tmp_path, export_dir, db_path, **overrides):
    kwargs = {
        "validation_run_id": "VAL-DRILL-TEST-02",
        "mode": pv.MODE_DRILL,
        "event": synthetic_board.EVENT_KEYWORD,
        "report_seq": 2,
        "export_dir": export_dir,
        "work_root": tmp_path / "drills",
        "db_path": db_path,
    }
    kwargs.update(overrides)
    return vd.prepare_drill(**kwargs)


# ── 備場 ────────────────────────────────────────────────────────


def test_prepare_drill_freezes_input_and_locks_cutoff(tmp_path, export_dir, db_path):
    result = _prepare(tmp_path, export_dir, db_path)

    assert result["mode_label"] == "模擬演練"
    # 截止時間取自看板自己記的官方 cutoff，不是「現在幾點」。
    assert result["data_cutoff"] == "2026-09-01T11:00:00+08:00"
    assert "report_cutoffs" in result["cutoff_source"]
    assert result["frozen_file_count"] == len(synthetic_board.HEADERS)

    run = pv.get_run("VAL-DRILL-TEST-02", db_path=db_path)
    assert run["mode"] == pv.MODE_DRILL
    assert run["data_cutoff"] == result["data_cutoff"]
    assert run["snapshot_digest"] == result["snapshot_digest"]

    paths = vd.drill_paths("VAL-DRILL-TEST-02", work_root=tmp_path / "drills", report_seq=2)
    assert paths["brief"].exists()
    assert paths["manual_record"].exists()
    assert paths["runbook"].exists()
    assert not vd.verify_input_digest(paths["input_digest"], paths["frozen_tables"])


def test_prepare_drill_does_not_produce_any_report(tmp_path, export_dir, db_path):
    """備場階段不得有任何成品——先有答案的演練不是演練。"""
    _prepare(tmp_path, export_dir, db_path)

    assert pv.list_versions("VAL-DRILL-TEST-02", db_path=db_path) == []
    assert pv.list_comparisons("VAL-DRILL-TEST-02", db_path=db_path) == []


def test_prepare_drill_is_reproducible_digest(tmp_path, export_dir, db_path):
    """同一批輸入重跑備場，指紋必須一樣（指紋不綁本機路徑）。"""
    first = _prepare(tmp_path, export_dir, db_path)
    second = _prepare(
        tmp_path, export_dir, db_path, work_root=tmp_path / "drills2"
    )
    assert first["snapshot_digest"] == second["snapshot_digest"]


def test_prepare_drill_rejects_historical_replay_mode(tmp_path, export_dir, db_path):
    with pytest.raises(vd.DrillError, match="模式只能是"):
        _prepare(tmp_path, export_dir, db_path, mode=pv.MODE_HISTORICAL_REPLAY)


def test_prepare_drill_rejects_unknown_report_seq(tmp_path, export_dir, db_path):
    with pytest.raises(vd.DrillError, match="查無第 99 報"):
        _prepare(tmp_path, export_dir, db_path, report_seq=99)


def test_prepare_drill_rejects_empty_export_dir(tmp_path, db_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(vd.DrillError, match="沒有任何 .tsv"):
        _prepare(tmp_path, empty, db_path)


def test_prepare_drill_does_not_overwrite_filled_manual_record(
    tmp_path, export_dir, db_path
):
    """重跑備場不得洗掉人工組已經填的時間。"""
    _prepare(tmp_path, export_dir, db_path)
    paths = vd.drill_paths("VAL-DRILL-TEST-02", work_root=tmp_path / "drills", report_seq=2)
    paths["manual_record"].write_text("已經被填過了", encoding="utf-8")

    _prepare(tmp_path, export_dir, db_path)
    assert paths["manual_record"].read_text(encoding="utf-8") == "已經被填過了"


# ── 題目本 ──────────────────────────────────────────────────────


def test_brief_excludes_composed_prose(tmp_path, export_dir, db_path):
    """題目本只給資料，不給系統已經寫好的敘述句。"""
    _prepare(tmp_path, export_dir, db_path)
    paths = vd.drill_paths("VAL-DRILL-TEST-02", work_root=tmp_path / "drills", report_seq=2)
    brief = paths["brief"].read_text(encoding="utf-8")

    for key in ("summary_casualty", "summary_shelter", "traffic_summary", "warning_zone"):
        assert f"`{key}`" not in brief
    assert "`raw_evidence`" not in brief
    # 但該有的東西要在：截止時間、指紋、八個章名、禁則。
    assert "2026-09-01T11:00:00+08:00" in brief
    assert "不得參考系統產出的草稿" in brief
    assert "捌、支援縣市應變處理情形" in brief


def test_input_digest_detects_tampering(tmp_path, export_dir, db_path):
    _prepare(tmp_path, export_dir, db_path)
    paths = vd.drill_paths("VAL-DRILL-TEST-02", work_root=tmp_path / "drills", report_seq=2)
    target = paths["frozen_tables"] / "eventdetail.tsv"
    target.write_text(target.read_text(encoding="utf-8") + "偷加一行\n", encoding="utf-8")

    problems = vd.verify_input_digest(paths["input_digest"], paths["frozen_tables"])
    assert any("內容與指紋不符" in problem for problem in problems)


def test_input_digest_detects_added_file(tmp_path, export_dir, db_path):
    _prepare(tmp_path, export_dir, db_path)
    paths = vd.drill_paths("VAL-DRILL-TEST-02", work_root=tmp_path / "drills", report_seq=2)
    (paths["frozen_tables"] / "extra.tsv").write_text("x\n", encoding="utf-8")

    problems = vd.verify_input_digest(paths["input_digest"], paths["frozen_tables"])
    assert any("多了未列入指紋" in problem for problem in problems)


# ── 人工紀錄表：正向 ────────────────────────────────────────────


FILLED_RECORD = """---
validation_run_id: VAL-DRILL-TEST-02
event: 演練測試颱風災害應變中心
report_seq: 2
author: 王承辦
started_at: 2026-09-02T09:00:00+08:00
completed_at: 2026-09-02T11:30:00+08:00
interventions:
  - type: correction
    reason: 陸章道路封閉筆數與看板對不上，回頭重數
    target: 陸、災情統計
    occurred_at: 2026-09-02T10:12:00+08:00
references:
  - 處置報告範本A
notes: 柒章格式花了不少時間
---

# 人工作業紀錄表
"""


def test_parse_manual_record_accepts_filled_form():
    record = vd.parse_manual_record(FILLED_RECORD)

    assert record["author"] == "王承辦"
    assert record["duration_seconds"] == 2 * 3600 + 30 * 60
    assert record["interventions"][0]["intervention_type"] == "correction"
    assert record["interventions"][0]["actor"] == "王承辦"
    assert record["references"] == ["處置報告範本A"]


# ── 人工紀錄表：失敗路徑（本階段的主角）────────────────────────


def test_parse_manual_record_rejects_template_placeholder():
    """樣板文字沒被替換＝沒填。不能當成「他填了這幾個字」。"""
    template = vd.render_manual_record_template(
        validation_run_id="VAL-DRILL-TEST-02",
        event="演練測試颱風災害應變中心",
        report_seq=2,
        data_cutoff="2026-09-01T11:00:00+08:00",
    )
    with pytest.raises(vd.DrillError, match="還是樣板文字"):
        vd.parse_manual_record(template)


@pytest.mark.parametrize("field", ["author", "started_at", "completed_at"])
def test_parse_manual_record_rejects_missing_required_field(field):
    text = FILLED_RECORD.replace(
        {
            "author": "author: 王承辦",
            "started_at": "started_at: 2026-09-02T09:00:00+08:00",
            "completed_at": "completed_at: 2026-09-02T11:30:00+08:00",
        }[field],
        f"{field}: ''",
    )
    with pytest.raises(vd.DrillError, match=f"`{field}` 沒有填寫"):
        vd.parse_manual_record(text)


def test_parse_manual_record_rejects_naive_time():
    """沒有時區的時間與系統端時間相減會得到一個錯的耗時，寧可當場失敗。"""
    text = FILLED_RECORD.replace(
        "started_at: 2026-09-02T09:00:00+08:00", "started_at: 2026-09-02T09:00:00"
    )
    with pytest.raises(vd.DrillError, match="缺少時區"):
        vd.parse_manual_record(text)


def test_parse_manual_record_rejects_unparseable_time():
    text = FILLED_RECORD.replace(
        "started_at: 2026-09-02T09:00:00+08:00", "started_at: 早上九點"
    )
    with pytest.raises(vd.DrillError, match="不是合法時間"):
        vd.parse_manual_record(text)


def test_parse_manual_record_rejects_reversed_times():
    """完成早於開始：系統不自作主張對調，因為那等於幫人決定他實際做了多久。"""
    text = FILLED_RECORD.replace(
        "completed_at: 2026-09-02T11:30:00+08:00",
        "completed_at: 2026-09-02T08:00:00+08:00",
    )
    with pytest.raises(vd.DrillError, match="沒有晚於開始時間"):
        vd.parse_manual_record(text)


def test_parse_manual_record_rejects_zero_second_report():
    """起訖相同會讓報告寫出「人工耗時 0 ms」——看起來跟真的一樣（H-03 實測）。"""
    text = FILLED_RECORD.replace(
        "completed_at: 2026-09-02T11:30:00+08:00",
        "completed_at: 2026-09-02T09:00:00+08:00",
    )
    with pytest.raises(vd.DrillError, match="不接受 0 秒"):
        vd.parse_manual_record(text)


@pytest.mark.parametrize("field", ["validation_run_id", "event", "report_seq"])
def test_parse_manual_record_requires_scope_fields(field):
    """場次欄位缺一不可：刪掉就能把別場的作業掛過來（H-03）。"""
    line = {
        "validation_run_id": "validation_run_id: VAL-DRILL-TEST-02",
        "event": "event: 演練測試颱風災害應變中心",
        "report_seq": "report_seq: 2",
    }[field]
    with pytest.raises(vd.DrillError, match=f"`{field}` 沒有填寫"):
        vd.parse_manual_record(FILLED_RECORD.replace(line + "\n", ""))


def test_parse_manual_record_rejects_intervention_outside_working_window():
    """區間外的介入時間不是筆誤就是別場的紀錄。"""
    text = FILLED_RECORD.replace(
        "occurred_at: 2026-09-02T10:12:00+08:00",
        "occurred_at: 2026-09-03T10:12:00+08:00",
    )
    with pytest.raises(vd.DrillError, match="不在作業區間內"):
        vd.parse_manual_record(text)


def test_parse_manual_record_rejects_intervention_without_reason():
    text = FILLED_RECORD.replace(
        "    reason: 陸章道路封閉筆數與看板對不上，回頭重數\n", ""
    )
    with pytest.raises(vd.DrillError, match="沒有寫原因"):
        vd.parse_manual_record(text)


def test_parse_manual_record_rejects_unknown_intervention_type():
    text = FILLED_RECORD.replace("type: correction", "type: 隨便改改")
    with pytest.raises(vd.DrillError, match="不合法"):
        vd.parse_manual_record(text)


def test_parse_manual_record_rejects_missing_front_matter():
    with pytest.raises(vd.DrillError, match="front-matter"):
        vd.parse_manual_record("# 只是一份報告，沒有表單")


def test_module_has_no_manual_time_default():
    """守住規則本身：本模組不得出現任何「沒填就給現在時間」的分支。

    這條測試防的是未來的自己——加一個 `or iso_now()` 讓腳本不要炸，是很自然的
    衝動，而它會安靜地把演練的耗時數字變成編的。
    """
    import ast
    import io as _io

    tree = ast.parse(_io.open(vd.__file__, encoding="utf-8").read())
    forbidden_calls = {"iso_now", "now", "utcnow", "today", "time", "getmtime"}
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = (
                func.attr if isinstance(func, ast.Attribute)
                else func.id if isinstance(func, ast.Name)
                else None
            )
            if name in forbidden_calls:
                found.append(f"{name}() at line {node.lineno}")
        if isinstance(node, ast.Attribute) and node.attr in {"st_mtime", "st_ctime"}:
            found.append(f".{node.attr} at line {node.lineno}")
    assert not found, (
        "validation_drill 不得從系統時鐘或檔案時間生出人工端時間，找到："
        + "、".join(found)
    )


# ── 狀態與下一個動作 ────────────────────────────────────────────


def test_drill_status_points_at_the_human_when_manual_missing(
    tmp_path, export_dir, db_path
):
    _prepare(tmp_path, export_dir, db_path)
    pv.register_version(
        "VAL-DRILL-TEST-02",
        side=pv.SIDE_AI,
        variant="board_replay",
        content="# AI 版",
        author_kind=pv.AUTHOR_SYSTEM,
        started_at="2026-09-02T09:00:00+08:00",
        completed_at="2026-09-02T09:00:05+08:00",
        event_key=synthetic_board.EVENT_KEYWORD,
        report_seq=2,
        db_path=db_path,
    )

    status = vd.drill_status(
        "VAL-DRILL-TEST-02",
        work_root=tmp_path / "drills",
        out_root=tmp_path / "evidence",
        db_path=db_path,
    )
    assert status["next_step"] == "manual_registered"
    assert status["next_actor"] == "人工組"
    assert "等待人工組" in status["next_action"]
    assert status["input_integrity"]["status"] == "ok"
    assert "模擬演練" in vd.render_status_text(status)


def test_drill_status_reports_broken_input(tmp_path, export_dir, db_path):
    _prepare(tmp_path, export_dir, db_path)
    paths = vd.drill_paths("VAL-DRILL-TEST-02", work_root=tmp_path / "drills", report_seq=2)
    (paths["frozen_tables"] / "rain.tsv").write_text("壞掉了\n", encoding="utf-8")

    status = vd.drill_status(
        "VAL-DRILL-TEST-02",
        work_root=tmp_path / "drills",
        out_root=tmp_path / "evidence",
        db_path=db_path,
    )
    assert status["input_integrity"]["status"] == "broken"


def test_drill_status_rejects_unknown_run(tmp_path, db_path):
    with pytest.raises(vd.DrillError, match="查無演練"):
        vd.drill_status("VAL-NOPE", work_root=tmp_path, db_path=db_path)


def test_prepare_drill_refuses_when_source_data_changed(tmp_path, export_dir, db_path):
    """來源資料在演練期間被更新過：不得靜靜換掉輸入。

    `create_run()` 對已存在的 run 只比 `data_cutoff` 就冪等回傳，所以少了這道檢查，
    重跑備場會留下一個新的 INPUT_DIGEST.txt，而帳本裡還是舊指紋——
    兩組拿到的其實不是同一批輸入，報告卻照樣宣稱是。
    """
    _prepare(tmp_path, export_dir, db_path)
    source = export_dir / "eventdetail.tsv"
    source.write_text(
        source.read_text(encoding="utf-8")
        + "999\t1\t5\t3\t池上鄉\t新增災情\t2026-09-01 10:00:00\t1\n",
        encoding="utf-8",
    )

    with pytest.raises(vd.DrillError, match="來源資料已經變了"):
        _prepare(tmp_path, export_dir, db_path)
