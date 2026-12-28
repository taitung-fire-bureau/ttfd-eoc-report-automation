"""平行演練端到端整合測試（階段 10）。

走的是**真正的 CLI 進入點**（`validation_run.main`）與**真正的產報函式**
（`board_replay_generate.generate`），輸入是合成的看板 TSV。沒有 stub 產報，
因為這一階段要驗的正是「AI 那一邊是不是正式產報路徑產出來的」。

覆蓋：備場 → AI 版 → 人工版 → 比對 → 產報告 → check，
以及三條失敗路徑（人工版缺席時不得結案、凍結輸入被改動時不得產 AI 版、
人工紀錄表沒填時間時不得登錄）。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.scripts import validation_run
from backend.services import parallel_validation as pv
from backend.services import validation_drill as vd
from backend.services import validation_report as vr
from tests.support import synthetic_board

RUN_ID = "VAL-DRILL-INTEG-02"
REPORT_SEQ = 2
AUTHOR = "林承辦"

MANUAL_REPORT = """# 臺東縣災害應變中心處置報告內容(第二報-11時)

統計截止時間：115/9/1 11：00

## 壹、災情簡要

### 上班、上課情形
本縣今日正常上班、正常上課。
### 人員傷亡情形：無

## 陸、災情統計

| 類別 | 件數 |
|---|---|
| 道路 | 1 |
"""


def _manual_record(started="2026-09-02T09:00:00+08:00",
                   completed="2026-09-02T11:30:00+08:00") -> str:
    return f"""---
validation_run_id: {RUN_ID}
event: {synthetic_board.EVENT_KEYWORD}
report_seq: {REPORT_SEQ}
author: {AUTHOR}
started_at: {started}
completed_at: {completed}
interventions:
  - type: correction
    reason: 陸章件數與看板對不上，回頭重數
    target: 陸、災情統計
references:
  - 處置報告範本A
notes: 柒章格式花了不少時間
---

# 人工作業紀錄表
"""


@pytest.fixture()
def drill_env(tmp_path, monkeypatch):
    """合成看板輸入 + 隔離的輸出目錄。DB 由 conftest 的 autouse fixture 導到 tmp。"""
    # 產報敘述段預設走規則式；明確清掉 LLM 設定，避免測試偶爾去打模型。
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    src = synthetic_board.write_export_dir(tmp_path / "board_src")
    return {
        "export_dir": src,
        "work_root": tmp_path / "drills",
        "out_root": tmp_path / "evidence",
        "paths": vd.drill_paths(
            RUN_ID, work_root=tmp_path / "drills", report_seq=REPORT_SEQ
        ),
    }


def _cli(env, *args) -> int:
    return validation_run.main(["--out-root", str(env["out_root"]), *args])


def _prepare(env) -> int:
    return _cli(
        env, "drill-prepare",
        "--run", RUN_ID,
        "--event", synthetic_board.EVENT_KEYWORD,
        "--report-seq", str(REPORT_SEQ),
        "--export-dir", str(env["export_dir"]),
        "--work-root", str(env["work_root"]),
    )


def _drill_ai(env) -> int:
    return _cli(env, "drill-ai", "--run", RUN_ID, "--work-root", str(env["work_root"]))


def _drill_manual(env) -> int:
    return _cli(
        env, "drill-manual", "--run", RUN_ID, "--work-root", str(env["work_root"])
    )


def _finalize(env) -> int:
    return _cli(
        env, "drill-finalize", "--run", RUN_ID, "--work-root", str(env["work_root"])
    )


def _submit_manual(env, record: str | None = None) -> None:
    env["paths"]["manual_record"].write_text(
        record or _manual_record(), encoding="utf-8"
    )
    env["paths"]["manual_report"].write_text(MANUAL_REPORT, encoding="utf-8")


# ── 完整流程 ────────────────────────────────────────────────────


def test_full_drill_flow(drill_env, capsys):
    assert _prepare(drill_env) == 0
    assert _drill_ai(drill_env) == 0
    _submit_manual(drill_env)
    assert _drill_manual(drill_env) == 0
    assert _finalize(drill_env) == 0

    out_dir = drill_env["out_root"] / RUN_ID
    manifest = json.loads((out_dir / vr.MANIFEST_NAME).read_text(encoding="utf-8"))

    # 模式標籤與免責聲明只能從程式取，且必須是「模擬演練」。
    assert manifest["mode"] == pv.MODE_DRILL
    assert manifest["mode_label"] == "模擬演練"
    assert "不得**與真實事件的統計合併呈現" in manifest["mode_disclaimer"]

    # 兩邊版本都在，各自有真實計時。
    versions = {version["side"]: version for version in manifest["versions"]}
    assert versions[pv.SIDE_MANUAL]["author_kind"] == pv.AUTHOR_HUMAN
    assert versions[pv.SIDE_MANUAL]["duration_ms"] == 150 * 60 * 1000
    assert versions[pv.SIDE_AI]["author_kind"] == pv.AUTHOR_SYSTEM
    assert versions[pv.SIDE_AI]["duration_ms"] is not None

    # 比對方向：基準＝人工版，所以 missing 讀作「AI 漏填」。
    comparison = manifest["comparisons"][0]
    assert comparison["pair_kind"] == "manual_vs_ai"
    assert comparison["comparable"]
    assert comparison["baseline_version_id"] == versions[pv.SIDE_MANUAL]["version_id"]

    # 產物自洽（含從 CSV 重算計數）。
    assert vr.check_report(out_dir) == []
    assert _cli(drill_env, "check", "--run", RUN_ID) == 0


def test_drill_output_does_not_touch_committed_fixtures(drill_env):
    """演練不得覆寫版控中的 fixture，也不得覆寫事件當時保存的系統版。"""
    fixture_dir = (
        Path(validation_run.ROOT) / "tests" / "fixtures" / "board_replay"
        / synthetic_board.EVENT_KEYWORD
    )
    preserved_dir = (
        Path(validation_run.ROOT) / "歷年處置報告_依事件"
        / synthetic_board.EVENT_KEYWORD
    )
    assert _prepare(drill_env) == 0
    assert _drill_ai(drill_env) == 0

    assert not fixture_dir.exists()
    assert not preserved_dir.exists()
    assert (drill_env["paths"]["ai"] / f"seq_{REPORT_SEQ:02d}.md").exists()
    assert (drill_env["paths"]["ai"] / f"seq_{REPORT_SEQ:02d}.json").exists()


def test_ai_version_comes_from_the_real_report_generator(drill_env):
    """AI 版的內容必須就是正式產報函式寫出來的那份，逐位元相同。"""
    assert _prepare(drill_env) == 0
    assert _drill_ai(drill_env) == 0

    produced = (drill_env["paths"]["ai"] / f"seq_{REPORT_SEQ:02d}.md").read_text(
        encoding="utf-8"
    )
    version = next(
        v for v in pv.list_versions(RUN_ID) if v["side"] == pv.SIDE_AI
    )
    assert version["content"] == produced
    assert version["run_id"].endswith(RUN_ID)


def test_pipeline_evidence_is_attached_and_honest(drill_env):
    assert _prepare(drill_env) == 0
    assert _drill_ai(drill_env) == 0
    _submit_manual(drill_env)
    assert _drill_manual(drill_env) == 0
    assert _finalize(drill_env) == 0

    manifest = json.loads(
        (drill_env["out_root"] / RUN_ID / vr.MANIFEST_NAME).read_text(encoding="utf-8")
    )
    evidence = manifest["pipeline_evidence"]
    assert len(evidence) == 1
    entry = evidence[0]

    # 量測列是正式產報函式自己寫的，所以查得到。
    assert entry["status"] == pv.EVIDENCE_PRESENT
    assert entry["run_kind"] == "replay"
    assert entry["trigger_type"] == "board_replay"
    # 但這條路徑不含 A3／階段 5 檢核 → 標不適用，**不是 0**。
    assert entry["rule_blocks"]["status"] == pv.EVIDENCE_NOT_APPLICABLE
    assert entry["ai_hints"]["status"] == pv.EVIDENCE_NOT_APPLICABLE
    assert "count" not in entry["rule_blocks"]
    # fallback 三桶是實際量到的，分開列。
    assert entry["fallback"]["status"] == pv.EVIDENCE_PRESENT


def test_interventions_and_names_are_recorded_but_not_published(drill_env):
    assert _prepare(drill_env) == 0
    assert _drill_ai(drill_env) == 0
    _submit_manual(drill_env)
    assert _drill_manual(drill_env) == 0
    assert _finalize(drill_env) == 0

    # DB 那份留原文，供有權限者複驗。
    interventions = pv.list_interventions(RUN_ID)
    assert len(interventions) == 1
    assert interventions[0]["actor"] == AUTHOR

    # 進版控那份不得有姓名。
    out_dir = drill_env["out_root"] / RUN_ID
    for name in (*vr.CHECKSUMMED, vr.CHECKSUMS_NAME):
        assert AUTHOR not in (out_dir / name).read_text(encoding="utf-8-sig")


def test_drill_manual_is_idempotent_on_interventions(drill_env):
    assert _prepare(drill_env) == 0
    assert _drill_ai(drill_env) == 0
    _submit_manual(drill_env)
    assert _drill_manual(drill_env) == 0
    assert _drill_manual(drill_env) == 0

    assert len(pv.list_interventions(RUN_ID)) == 1


def test_summarize_all_lists_the_drill_once_complete(drill_env):
    assert _prepare(drill_env) == 0
    assert _drill_ai(drill_env) == 0
    _submit_manual(drill_env)
    assert _drill_manual(drill_env) == 0
    assert _finalize(drill_env) == 0

    summary = vr.summarize_all(out_root=drill_env["out_root"])
    drill_bucket = next(
        item for item in summary["by_mode"] if item["mode"] == pv.MODE_DRILL
    )
    assert drill_bucket["run_count"] == 1
    assert drill_bucket["comparable_count"] == 1
    assert summary["invalid_runs"] == []


# ── 失敗路徑 ────────────────────────────────────────────────────


def test_finalize_refuses_while_the_human_side_is_missing(drill_env, capsys):
    """人工版沒交回來之前，不得產出任何標著「模擬演練」的比較報告。"""
    assert _prepare(drill_env) == 0
    assert _drill_ai(drill_env) == 0

    assert _finalize(drill_env) == 1
    assert not (drill_env["out_root"] / RUN_ID / vr.MANIFEST_NAME).exists()
    captured = capsys.readouterr()
    assert "等待人工組" in captured.out


def test_report_command_also_blocked_before_the_human_side_exists(drill_env):
    """守門掛在產出的必經之路上：繞過 drill-finalize 直接下 report 也一樣寫不出來。"""
    assert _prepare(drill_env) == 0
    assert _drill_ai(drill_env) == 0

    assert _cli(drill_env, "report", "--run", RUN_ID) == 2
    assert not (drill_env["out_root"] / RUN_ID / vr.MANIFEST_NAME).exists()


def test_drill_ai_refuses_tampered_frozen_input(drill_env, capsys):
    assert _prepare(drill_env) == 0
    frozen = drill_env["paths"]["frozen_tables"] / "eventdetail.tsv"
    frozen.write_text(frozen.read_text(encoding="utf-8") + "偷加\n", encoding="utf-8")

    assert _drill_ai(drill_env) == 2
    assert pv.list_versions(RUN_ID) == []
    assert "拒絕產出 AI 版" in capsys.readouterr().err


def test_drill_manual_refuses_record_without_times(drill_env, capsys):
    assert _prepare(drill_env) == 0
    assert _drill_ai(drill_env) == 0
    _submit_manual(drill_env, record=_manual_record().replace(
        "started_at: 2026-09-02T09:00:00+08:00", "started_at: ''"
    ))

    assert _drill_manual(drill_env) == 2
    assert not [v for v in pv.list_versions(RUN_ID) if v["side"] == pv.SIDE_MANUAL]
    assert "`started_at` 沒有填寫" in capsys.readouterr().err


def test_drill_manual_refuses_when_the_human_has_not_submitted(drill_env, capsys):
    assert _prepare(drill_env) == 0
    assert _drill_ai(drill_env) == 0

    assert _drill_manual(drill_env) == 2
    assert "找不到人工版報告" in capsys.readouterr().err


def test_drill_manual_refuses_a_form_from_another_drill(drill_env, capsys):
    assert _prepare(drill_env) == 0
    assert _drill_ai(drill_env) == 0
    _submit_manual(drill_env, record=_manual_record().replace(
        f"validation_run_id: {RUN_ID}", "validation_run_id: VAL-DRILL-OTHER-01"
    ))

    assert _drill_manual(drill_env) == 2
    assert "拿錯了場次" in capsys.readouterr().err


def test_drill_commands_reject_a_historical_replay_run(drill_env, capsys):
    """回溯 run 不得被當成演練場次操作——兩者的證據強度不同。"""
    pv.create_run(
        "VAL-REPLAY-X", mode=pv.MODE_HISTORICAL_REPLAY, event_key="X", report_seq=1,
        data_cutoff="2026-09-01T11:00:00+08:00", cutoff_source="test",
    )
    assert _cli(
        drill_env, "drill-ai", "--run", "VAL-REPLAY-X",
        "--work-root", str(drill_env["work_root"]),
    ) == 2
    assert "不是平行演練場次" in capsys.readouterr().err


def test_generic_register_cannot_forge_a_manual_side(drill_env, capsys):
    """階段 10 H-01：通用 `register` 是「不可代填」的完整旁路。

    外部審查實測過：完全不碰人工紀錄表，用 `register --side manual --author-kind human
    --started-at ... --completed-at ...` 登錄一份系統自己產的 Markdown，
    五個指令全部成功，產物照樣寫著「模擬演練／人工耗時 60 秒」。
    """
    assert _prepare(drill_env) == 0
    assert _drill_ai(drill_env) == 0
    forged = drill_env["paths"]["manual"] / "forged.md"
    forged.write_text(MANUAL_REPORT, encoding="utf-8")

    code = _cli(
        drill_env, "register", "--run", RUN_ID,
        "--side", "manual", "--variant", "forged",
        "--file", str(forged),
        "--author-kind", "human", "--author", "沒有這個人",
        "--started-at", "2026-09-02T09:00:00+08:00",
        "--completed-at", "2026-09-02T09:01:00+08:00",
        "--event", synthetic_board.EVENT_KEYWORD,
        "--report-seq", str(REPORT_SEQ),
    )

    assert code == 2
    assert "只能由 `drill-manual`" in capsys.readouterr().err
    assert not [v for v in pv.list_versions(RUN_ID) if v["side"] == pv.SIDE_MANUAL]


def test_manual_record_from_another_drill_is_rejected(drill_env, capsys):
    """階段 10 H-03：刪掉場次編號就能挪用別場紀錄表。"""
    assert _prepare(drill_env) == 0
    assert _drill_ai(drill_env) == 0
    _submit_manual(drill_env, record=_manual_record().replace(
        f"report_seq: {REPORT_SEQ}", "report_seq: 7"
    ))

    assert _drill_manual(drill_env) == 2
    assert "報次：紀錄表寫" in capsys.readouterr().err


def test_manual_version_records_its_provenance(drill_env):
    """人工版要帶著「我是從哪一張紀錄表來的」。"""
    assert _prepare(drill_env) == 0
    assert _drill_ai(drill_env) == 0
    _submit_manual(drill_env)
    assert _drill_manual(drill_env) == 0

    manual = next(
        v for v in pv.list_versions(RUN_ID) if v["side"] == pv.SIDE_MANUAL
    )
    assert manual["registration_kind"] == pv.REGISTRATION_DRILL_MANUAL
    assert len(manual["record_sha256"]) == 64


def test_both_sides_input_digests_are_recorded_separately(drill_env):
    """階段 10 H-02：兩邊輸入同源但不同呈現，各自的指紋都要留。"""
    assert _prepare(drill_env) == 0
    run = pv.get_run(RUN_ID)
    entries = json.loads(run["snapshot_ref"])
    roles = {entry["role"] for entry in entries}

    assert roles == {"ai_input", "manual_brief"}
    brief = next(e for e in entries if e["role"] == "manual_brief")
    assert brief["sha256"]

    # 產物必須自己講清楚，不能只寫在技術文件的「已知限制」段。
    assert _drill_ai(drill_env) == 0
    _submit_manual(drill_env)
    assert _drill_manual(drill_env) == 0
    assert _finalize(drill_env) == 0
    manifest = json.loads(
        (drill_env["out_root"] / RUN_ID / vr.MANIFEST_NAME).read_text(encoding="utf-8")
    )
    assert any("同源但不同呈現" in item for item in manifest["disclaimers"])
    assert any("不得**宣稱「兩組使用相同輸入」" in item for item in manifest["disclaimers"])
