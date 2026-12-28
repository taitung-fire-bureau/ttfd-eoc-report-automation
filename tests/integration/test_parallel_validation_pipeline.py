"""平行驗證接進正式流程的整合測試（階段 9）。

分成三層，每一層回答一個不同的問題：

1. **接線**——正式產報流程（路徑乙 `run_pipeline`、回溯路徑 `board_replay_generate`）
   是不是真的會把產出登錄成 AI 版。只測服務層等於只證明「寫得進去」，
   不證明「產報流程真的會去寫」（階段 7／8 連續踩到的同一個坑）。
2. **CLI 端到端**——`validation_run.py historical-replay` 一行跑完，
   產出的報告與 manifest 自洽、`check` 綠燈。
3. **失敗路徑**——登錄失敗不得擋產報；改過的產物與標籤要被 `check` 抓到。
"""
from __future__ import annotations

import io
import json
import shutil
from pathlib import Path

import pytest

import backend.scripts.board_replay_generate as brg
import backend.scripts.run_pipeline as rp
import backend.scripts.validation_run as cli
from backend.services import parallel_validation as pv
from backend.services import validation_report
from tests.failure_injection._harness import (
    CLEAN_BODY_NO_NUMBERS,
    minimal_data,
    patch_ai_nodes,
    patch_board,
    stub_a4,
    stub_a5,
)

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture()
def env(tmp_path, monkeypatch):
    db = tmp_path / "eoc.sqlite"
    monkeypatch.setenv("EOC_SQLITE_PATH", str(db))
    monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(tmp_path / "audit-ledger.json"))
    monkeypatch.setenv("EOC_RUN_METRICS", "on")
    return db


def _run_pipeline(monkeypatch, payload_extra: dict) -> dict:
    patch_board(monkeypatch, emic=None)
    patch_ai_nodes(monkeypatch)
    stub_a4(monkeypatch)
    stub_a5(monkeypatch, body=CLEAN_BODY_NO_NUMBERS)
    payload = {"data": minimal_data(), "reportSeq": 1}
    payload.update(payload_extra)
    return rp.run_pipeline(payload)


# ── 1. 接線：路徑乙 ─────────────────────────────────────────────


def test_pipeline_registers_ai_version_when_validation_run_given(monkeypatch, env):
    """帶了 `validationRunId` 的正式產報，草稿必須成為那次驗證的 AI 版。"""
    pv.create_run(
        "VAL-PIPE", mode=pv.MODE_DRILL, event_key="測試颱風", report_seq=1,
        data_cutoff="2026-09-01T12:00:00+08:00", cutoff_source="test",
        db_path=env,
    )
    result = _run_pipeline(
        monkeypatch,
        {"runId": "RUN-PIPE-1", "source": "mock", "eventName": "測試颱風",
         "validationRunId": "VAL-PIPE"},
    )
    assert result["stoppedAt"] == "complete"
    assert result["parallelValidation"]["validationRunId"] == "VAL-PIPE"

    versions = pv.list_versions("VAL-PIPE", db_path=env)
    ai = [v for v in versions if v["side"] == pv.SIDE_AI]
    assert len(ai) == 1, "正式產報跑完了，AI 版卻沒有被登錄"
    assert ai[0]["presence"] == pv.PRESENCE_PRESENT
    assert ai[0]["run_id"] == "RUN-PIPE-1"
    assert ai[0]["author_kind"] == pv.AUTHOR_SYSTEM
    # 要求 4：AI 端的起訖時間必須是這次產報真的量到的
    assert ai[0]["started_at"] and ai[0]["completed_at"]
    assert ai[0]["duration_ms"] is not None and ai[0]["duration_ms"] >= 0
    assert ai[0]["content_sha256"] == pv.sha256_text(result["draftReport"]["body"])


def test_pipeline_untouched_when_no_validation_run_given(monkeypatch, env):
    """平行驗證是刻意發起的活動，不是每次產報的副作用。"""
    result = _run_pipeline(
        monkeypatch, {"runId": "RUN-PIPE-2", "source": "mock", "eventName": "測試颱風"},
    )
    assert result["parallelValidation"] is None
    assert pv.list_runs(db_path=env) == []


def test_pipeline_survives_validation_registration_failure(monkeypatch, env):
    """失敗路徑：驗證登錄壞掉不得讓災害應變報告產不出來。

    連補登缺席版本都失敗時，回傳 `registration_failed` 讓呼叫端看得到——
    **不是 `None`**。回 `None` 時「沒有要求驗證」與「驗證登錄整個失敗」在
    回傳值上長得一模一樣（階段 9 外部程式審查 H-05）。
    """
    def _boom(*args, **kwargs):
        raise RuntimeError("validation store down")

    monkeypatch.setattr(pv, "register_version", _boom)
    result = _run_pipeline(
        monkeypatch,
        {"runId": "RUN-PIPE-3", "source": "mock", "eventName": "測試颱風",
         "validationRunId": "VAL-NOT-CREATED"},
    )
    assert result["stoppedAt"] == "complete"
    assert result["draftReport"]["body"]
    assert result["parallelValidation"]["status"] == "registration_failed"
    assert result["parallelValidation"]["versionId"] is None
    # 產報結果會送到瀏覽器：原因只帶錯誤碼與白話說明，例外原文只進 stderr 日誌。
    assert result["parallelValidation"]["reason"].startswith("[INTERNAL_ERROR]")
    assert "validation store down" not in result["parallelValidation"]["reason"]


def test_pipeline_registration_fails_loudly_for_unknown_validation_run(
    monkeypatch, env, capsys,
):
    """驗證不存在時要在 stderr 說出來，**不得靜默**（產報照樣完成）。"""
    result = _run_pipeline(
        monkeypatch,
        {"runId": "RUN-PIPE-4", "source": "mock", "eventName": "測試颱風",
         "validationRunId": "VAL-DOES-NOT-EXIST"},
    )
    assert result["stoppedAt"] == "complete"
    assert result["parallelValidation"]["status"] == "registration_failed"
    assert "平行驗證版本登錄失敗" in capsys.readouterr().err


def test_pipeline_records_absent_version_when_ai_side_cannot_be_registered(
    monkeypatch, env,
):
    """H-05 正向：AI 版登錄不成時，帳上要留下一筆「缺席＋原因」。

    先前只寫 stderr 就回 `None`，於是那次驗證會**沒有 AI 版、沒有比對**，
    摘要卻仍列出它——文件所稱「會落成不可比」根本沒有實作。
    """
    pv.create_run(
        "VAL-ABSENT", mode=pv.MODE_DRILL, event_key="測試颱風", report_seq=1,
        data_cutoff="2026-09-01T12:00:00+08:00", cutoff_source="test", db_path=env,
    )
    # 先佔掉 `pipeline` 這個 variant 且內容不同 → append-only 會拒絕正式登錄。
    pv.register_version(
        "VAL-ABSENT", side=pv.SIDE_AI, variant="pipeline",
        content="另一份完全不同的草稿內容", author_kind=pv.AUTHOR_SYSTEM,
        event_key="測試颱風", report_seq=1, db_path=env,
    )
    result = _run_pipeline(
        monkeypatch,
        {"runId": "RUN-PIPE-5", "source": "mock", "eventName": "測試颱風",
         "validationRunId": "VAL-ABSENT"},
    )
    assert result["stoppedAt"] == "complete"
    assert result["parallelValidation"]["status"] == "registered_absent"

    absent = [
        v for v in pv.list_versions("VAL-ABSENT", db_path=env)
        if v["presence"] == pv.PRESENCE_ABSENT
    ]
    assert len(absent) == 1, "登錄失敗必須在帳上留下缺席紀錄"
    assert "RUN-PIPE-5" in absent[0]["absent_reason"]


def test_pipeline_refuses_to_attach_report_to_the_wrong_validation_run(
    monkeypatch, env, capsys,
):
    """H-03：事件／報次對不上時必須拒絕登錄，而不是照樣掛進去。

    先前 `register_version` 只確認 run 存在，於是可以把 B 事件第二報的產報掛進
    A 事件第一報的驗證，報告照樣宣稱兩端使用同一份鎖定資料。
    """
    pv.create_run(
        "VAL-EVENT-A", mode=pv.MODE_DRILL, event_key="甲颱風", report_seq=1,
        data_cutoff="2026-09-01T12:00:00+08:00", cutoff_source="test", db_path=env,
    )
    result = _run_pipeline(
        monkeypatch,
        {"runId": "RUN-PIPE-6", "source": "mock", "eventName": "乙颱風",
         "reportSeq": 2, "validationRunId": "VAL-EVENT-A"},
    )
    assert result["stoppedAt"] == "complete", "守門不得擋住產報本身"
    present = [
        v for v in pv.list_versions("VAL-EVENT-A", db_path=env)
        if v["presence"] == pv.PRESENCE_PRESENT
    ]
    assert present == [], "事件對不上的草稿不得被登錄為這次驗證的 AI 版"
    assert "事件不符" in capsys.readouterr().err


# ── 1b. 接線：回溯產報路徑 ─────────────────────────────────────


def _fake_tables() -> dict:
    """`board_replay_generate.generate` 需要的最小 tables。"""
    return {
        "eventheader": [{"id": "1", "title": "測試颱風災害應變中心"}],
        "statusheader": [
            {"id": "10", "eventheader_id": "1",
             "title": "測試颱風處置報告(第一報-18時)",
             "indate": "2026-09-01 18:05:00"},
        ],
        "eventtype": [], "unit": [], "eventdetail": [],
        "rain": [], "wind": [], "rescue": [], "river": [],
        "stoneyellow": [], "stonered": [], "evacuation": [], "shelter": [],
        "casualties": [], "mountcontact": [], "fisherman": [],
        "citycenter": [], "floodview": [], "water": [], "electricity": [],
    }


def test_board_replay_registers_ai_version(env, tmp_path, monkeypatch):
    monkeypatch.setattr(brg, "ROOT", tmp_path)
    monkeypatch.setattr(brg, "EVENT_DIR", tmp_path / "events")
    pv.create_run(
        "VAL-BOARD", mode=pv.MODE_HISTORICAL_REPLAY, event_key="測試颱風",
        report_seq=1, data_cutoff="2026-09-01T18:00:00+08:00",
        cutoff_source="test", db_path=env,
    )
    brg.generate(
        _fake_tables(), "測試颱風", 1, docx=False, validation_run_id="VAL-BOARD",
    )
    versions = pv.list_versions("VAL-BOARD", db_path=env)
    ai = [v for v in versions if v["side"] == pv.SIDE_AI]
    assert len(ai) == 1
    assert ai[0]["variant"] == "board_replay"
    assert ai[0]["started_at"] and ai[0]["completed_at"]


def test_board_replay_without_validation_run_registers_nothing(
    env, tmp_path, monkeypatch,
):
    monkeypatch.setattr(brg, "ROOT", tmp_path)
    monkeypatch.setattr(brg, "EVENT_DIR", tmp_path / "events")
    brg.generate(_fake_tables(), "測試颱風", 1, docx=False)
    assert pv.list_runs(db_path=env) == []


# ── 2. CLI 端到端 ───────────────────────────────────────────────


PRESERVED = """# 臺東縣災害應變中心處置報告內容(第一報-18時)

統計截止時間：115/9/1 18：00

當時的開頭敘述段。

## 災情簡要（資料來源：災情看板）

### 上班、上課情形
人事處：蘭嶼鄉停止上班。
"""


@pytest.fixture()
def replay_dirs(tmp_path):
    """一組最小但形狀真實的回溯輸入：快照 + 當時保存的系統版。"""
    snapshot_dir = tmp_path / "snapshots" / "測試颱風災害應變中心"
    snapshot_dir.mkdir(parents=True)
    preserved_dir = tmp_path / "preserved"
    preserved_dir.mkdir()
    snapshot = {
        "run_id": "測試颱風",
        "report_seq": 1,
        "compiled_time": "2026-09-01T18:00:00+08:00",
        "raw_evidence": [],
        "d_state_vector": {"timestamp": "2026-09-01T18:00:00+08:00"},
    }
    with io.open(snapshot_dir / "seq_01.json", "w", encoding="utf-8") as handle:
        json.dump(snapshot, handle, ensure_ascii=False)
    (preserved_dir / "seq_01.md").write_text(PRESERVED, encoding="utf-8")
    return snapshot_dir, preserved_dir


def _cli(env, out_root, *args) -> int:
    return cli.main(["--db", str(env), "--out-root", str(out_root), *args])


def test_cli_historical_replay_end_to_end(env, tmp_path, replay_dirs, capsys):
    snapshot_dir, preserved_dir = replay_dirs
    out_root = tmp_path / "out"
    rc = _cli(
        env, out_root, "historical-replay", "--event", "測試颱風",
        "--snapshot-dir", str(snapshot_dir), "--preserved-dir", str(preserved_dir),
    )
    assert rc == 0
    stdout = capsys.readouterr().out
    # 要求 9：CLI 收尾必須說出這是哪一種驗證，並明講不得被當成平行測試
    assert "只能標示為「歷史回溯驗證」" in stdout
    assert "**不得**標示為「真實事件人工×AI 同步平行測試」" in stdout

    run_id = "VAL-REPLAY-測試颱風-01"
    run = pv.get_run(run_id, db_path=env)
    assert run["mode"] == pv.MODE_HISTORICAL_REPLAY
    # 要求 2：截止時間鎖自快照，不是現在時間
    assert run["data_cutoff"] == "2026-09-01T18:00:00+08:00"
    assert "compiled_time" in run["cutoff_source"]
    assert run["snapshot_digest"]

    versions = {v["side"] + "/" + v["variant"]: v
                for v in pv.list_versions(run_id, db_path=env)}
    assert versions["ai/preserved"]["presence"] == pv.PRESENCE_PRESENT
    assert versions["ai/reproduced"]["presence"] == pv.PRESENCE_PRESENT
    # 要求 3：人工版缺席要留紀錄與理由，不能整個不存在
    assert versions["manual/handwritten"]["presence"] == pv.PRESENCE_ABSENT
    assert versions["manual/handwritten"]["absent_reason"]

    comparisons = pv.list_comparisons(run_id, db_path=env)
    assert len(comparisons) == 2
    kinds = {c["pair_kind"]: c for c in comparisons}
    assert kinds["ai_vs_ai"]["comparable"] == 1
    assert kinds["manual_vs_ai"]["comparable"] == 0

    out_dir = out_root / run_id
    for name in (validation_report.MANIFEST_NAME, validation_report.COMPARISON_NAME,
                 validation_report.FINDINGS_NAME, validation_report.CHECKSUMS_NAME):
        assert (out_dir / name).exists(), f"缺少產物 {name}"
    assert validation_report.check_report(out_dir) == []


def test_cli_historical_replay_picks_up_manual_version_when_available(
    env, tmp_path, replay_dirs,
):
    """人工版事後補到手時，同一行指令就能把人工×AI 的比對補上。"""
    snapshot_dir, preserved_dir = replay_dirs
    manual_dir = tmp_path / "manual"
    manual_dir.mkdir()
    (manual_dir / "seq_01.md").write_text(
        PRESERVED.replace("蘭嶼鄉停止上班", "蘭嶼鄉、綠島鄉停止上班"), encoding="utf-8",
    )
    rc = _cli(
        env, tmp_path / "out", "historical-replay", "--event", "測試颱風",
        "--snapshot-dir", str(snapshot_dir), "--preserved-dir", str(preserved_dir),
        "--manual-dir", str(manual_dir),
        "--manual-author", "承辦A",
        "--manual-started-at", "2026-09-01T17:00:00+08:00",
        "--manual-completed-at", "2026-09-01T17:40:00+08:00",
    )
    assert rc == 0
    run_id = "VAL-REPLAY-測試颱風-01"
    manual = [
        v for v in pv.list_versions(run_id, db_path=env) if v["side"] == pv.SIDE_MANUAL
    ][0]
    assert manual["presence"] == pv.PRESENCE_PRESENT
    assert manual["duration_ms"] == 40 * 60 * 1000
    comparison = [
        c for c in pv.list_comparisons(run_id, db_path=env)
        if c["pair_kind"] == "manual_vs_ai"
    ][0]
    assert comparison["comparable"] == 1
    assert comparison["different_count"] + comparison["missing_count"] > 0


def test_cli_historical_replay_skips_snapshot_without_cutoff(
    env, tmp_path, replay_dirs, capsys,
):
    """失敗路徑：沒有截止時間的快照要被明確略過，不得用「現在」硬湊一個。"""
    snapshot_dir, preserved_dir = replay_dirs
    with io.open(snapshot_dir / "seq_02.json", "w", encoding="utf-8") as handle:
        json.dump({"run_id": "x", "report_seq": 2}, handle)
    rc = _cli(
        env, tmp_path / "out", "historical-replay", "--event", "測試颱風",
        "--snapshot-dir", str(snapshot_dir), "--preserved-dir", str(preserved_dir),
    )
    assert rc == 0
    assert "無法鎖定資料截止時間" in capsys.readouterr().err
    assert pv.get_run("VAL-REPLAY-測試颱風-02", db_path=env) is None


def test_cli_marks_preserved_version_absent_when_file_missing(
    env, tmp_path, replay_dirs,
):
    snapshot_dir, _ = replay_dirs
    rc = _cli(
        env, tmp_path / "out", "historical-replay", "--event", "測試颱風",
        "--snapshot-dir", str(snapshot_dir),
        "--preserved-dir", str(tmp_path / "does-not-exist"),
    )
    assert rc == 0
    versions = {
        v["variant"]: v
        for v in pv.list_versions("VAL-REPLAY-測試颱風-01", db_path=env)
        if v["side"] == pv.SIDE_AI
    }
    assert versions["preserved"]["presence"] == pv.PRESENCE_ABSENT
    assert versions["preserved"]["absent_reason"]


def test_cli_intervene_and_decide_are_recorded(env, tmp_path, replay_dirs):
    snapshot_dir, preserved_dir = replay_dirs
    out_root = tmp_path / "out"
    _cli(
        env, out_root, "historical-replay", "--event", "測試颱風",
        "--snapshot-dir", str(snapshot_dir), "--preserved-dir", str(preserved_dir),
    )
    run_id = "VAL-REPLAY-測試颱風-01"
    assert _cli(
        env, out_root, "intervene", "--run", run_id, "--type", "source_fix",
        "--reason", "壹章上班上課情形來源列填錯，回看板訂正後重產",
        "--actor", "承辦A", "--target", "壹章",
    ) == 0
    assert _cli(
        env, out_root, "decide", "--run", run_id, "--decision", "changes_requested",
        "--reason", "需回源頭訂正後重新產報",
    ) == 0
    assert _cli(env, out_root, "report", "--run", run_id) == 0

    manifest = json.loads(
        (out_root / run_id / validation_report.MANIFEST_NAME).read_text(encoding="utf-8")
    )
    assert manifest["counts"]["intervention_count"] == 1
    assert manifest["run"]["final_decision"] == "changes_requested"
    body = (out_root / run_id / validation_report.COMPARISON_NAME).read_text(
        encoding="utf-8"
    )
    assert "回看板訂正後重產" in body
    assert "changes_requested" in body


def test_cli_rejects_intervention_without_reason(env, tmp_path, replay_dirs, capsys):
    snapshot_dir, preserved_dir = replay_dirs
    out_root = tmp_path / "out"
    _cli(
        env, out_root, "historical-replay", "--event", "測試颱風",
        "--snapshot-dir", str(snapshot_dir), "--preserved-dir", str(preserved_dir),
    )
    rc = _cli(
        env, out_root, "intervene", "--run", "VAL-REPLAY-測試颱風-01",
        "--type", "correction", "--reason", "   ",
    )
    assert rc == 2
    assert "reason" in capsys.readouterr().err


def test_cli_historical_replay_is_reproducible(env, tmp_path, replay_dirs):
    """同一份輸入跑兩次，指紋與內容雜湊必須一致（append-only 也不得因此炸掉）。"""
    snapshot_dir, preserved_dir = replay_dirs
    out_root = tmp_path / "out"
    args = (
        "historical-replay", "--event", "測試颱風",
        "--snapshot-dir", str(snapshot_dir), "--preserved-dir", str(preserved_dir),
    )
    assert _cli(env, out_root, *args) == 0
    run_id = "VAL-REPLAY-測試颱風-01"
    first = {
        v["version_id"]: v["content_sha256"]
        for v in pv.list_versions(run_id, db_path=env)
    }
    assert _cli(env, out_root, *args) == 0
    second = {
        v["version_id"]: v["content_sha256"]
        for v in pv.list_versions(run_id, db_path=env)
    }
    assert first == second


# ── 3. 產物檢查的失敗路徑 ───────────────────────────────────────


def _prepare_report(env, tmp_path, replay_dirs) -> Path:
    snapshot_dir, preserved_dir = replay_dirs
    out_root = tmp_path / "out"
    _cli(
        env, out_root, "historical-replay", "--event", "測試颱風",
        "--snapshot-dir", str(snapshot_dir), "--preserved-dir", str(preserved_dir),
    )
    return out_root / "VAL-REPLAY-測試颱風-01"


def test_check_detects_hand_edited_mode_label(env, tmp_path, replay_dirs):
    """本階段最需要防的造假：把「歷史回溯驗證」改成「真實事件平行驗證」。"""
    out_dir = _prepare_report(env, tmp_path, replay_dirs)
    manifest_path = out_dir / validation_report.MANIFEST_NAME
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    payload["mode_label"] = "真實事件平行驗證"
    manifest_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    problems = validation_report.check_report(out_dir)
    assert any("模式標籤" in problem for problem in problems)


def test_check_detects_deleted_artifact_even_if_listed_line_removed(
    env, tmp_path, replay_dirs,
):
    """階段 8 H-04 的同款繞道：連同 checksums 那一行一起刪掉也要被抓到。"""
    out_dir = _prepare_report(env, tmp_path, replay_dirs)
    (out_dir / validation_report.FINDINGS_NAME).unlink()
    checksums = out_dir / validation_report.CHECKSUMS_NAME
    kept = [
        line
        for line in checksums.read_text(encoding="utf-8").splitlines()
        if validation_report.FINDINGS_NAME not in line
    ]
    checksums.write_text("\n".join(kept) + "\n", encoding="utf-8")
    assert validation_report.check_report(out_dir)


def test_check_detects_edited_findings_csv(env, tmp_path, replay_dirs):
    out_dir = _prepare_report(env, tmp_path, replay_dirs)
    findings = out_dir / validation_report.FINDINGS_NAME
    findings.write_text(
        findings.read_text(encoding="utf-8-sig") + "偽造,一,列\n", encoding="utf-8-sig",
    )
    problems = validation_report.check_report(out_dir)
    assert problems


def test_report_dir_contains_no_raw_report_body(env, tmp_path, replay_dirs):
    """產物會進版控：不得夾帶完整報告原文（原文只留在未進版控的 sqlite）。"""
    out_dir = _prepare_report(env, tmp_path, replay_dirs)
    manifest = (out_dir / validation_report.MANIFEST_NAME).read_text(encoding="utf-8")
    assert "當時的開頭敘述段" not in manifest or len(
        [line for line in manifest.splitlines() if "當時的開頭敘述段" in line]
    ) <= 2, "manifest 只該有節錄，不該有整段原文"
    assert '"content"' not in manifest


# ── 4. 併入階段 8 的 evidence manifest ─────────────────────────


def test_evidence_manifest_includes_validation_and_check_passes(
    env, tmp_path, replay_dirs,
):
    import backend.scripts.evidence_manifest as em

    _prepare_report(env, tmp_path, replay_dirs)
    out = tmp_path / "evidence"
    assert em.main([
        "--out", str(out), "--raw-dir", str(tmp_path / "raw"), "--db", str(env),
    ]) == 0
    manifest = json.loads((out / em.MANIFEST_NAME).read_text(encoding="utf-8"))
    section = manifest["parallel_validation"]
    assert section["runs"], "驗證跑過了，證據 manifest 卻沒有它"
    replay_bucket = [
        item for item in section["by_mode"]
        if item["mode"] == pv.MODE_HISTORICAL_REPLAY
    ][0]
    assert replay_bucket["run_count"] == len(section["runs"])
    assert em.main(["--out", str(out), "--check"]) == 0


def test_evidence_manifest_check_detects_forged_validation_label(
    env, tmp_path, replay_dirs,
):
    import backend.scripts.evidence_manifest as em

    _prepare_report(env, tmp_path, replay_dirs)
    out = tmp_path / "evidence"
    em.main(["--out", str(out), "--raw-dir", str(tmp_path / "raw"), "--db", str(env)])
    manifest_path = out / em.MANIFEST_NAME
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    payload["parallel_validation"]["runs"][0]["mode_label"] = "真實事件平行驗證"
    manifest_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    # checksums 會先抓到內容被改；把它一併重算，確保是**標籤檢查**本身在擋。
    em.write_outputs(out, payload)
    assert em.main(["--out", str(out), "--check"]) == 1


# ── 5. 真實巴威資料（存在才跑）─────────────────────────────────


BAWEI_SNAPSHOTS = ROOT / "tests" / "fixtures" / "board_replay" / "巴威颱風災害應變中心"


@pytest.mark.skipif(
    not BAWEI_SNAPSHOTS.exists(),
    reason="需要巴威保存快照（未進版控，開發機才有）",
)
def test_bawei_replay_counts_are_derived_from_files(env, tmp_path):
    """巴威回溯：**報數由檔案數決定**，程式裡沒有任何預期值。"""
    snapshot_count = len(list(BAWEI_SNAPSHOTS.glob("seq_*.json")))
    staged = tmp_path / "snapshots" / "巴威颱風災害應變中心"
    staged.parent.mkdir(parents=True)
    shutil.copytree(BAWEI_SNAPSHOTS, staged)
    out_root = tmp_path / "out"
    rc = _cli(
        env, out_root, "historical-replay", "--event", "巴威",
        "--snapshot-dir", str(staged),
        "--preserved-dir", str(tmp_path / "no-preserved"),
    )
    assert rc == 0
    runs = pv.list_runs(mode=pv.MODE_HISTORICAL_REPLAY, db_path=env)
    assert len(runs) == snapshot_count
    for run in runs:
        assert run["data_cutoff"], "每一報都必須有鎖定的資料截止時間"
        assert validation_report.check_report(
            out_root / run["validation_run_id"]
        ) == []


def test_manual_version_can_be_backfilled_after_an_absent_first_run(
    env, tmp_path, replay_dirs,
):
    """M-12：人工版事後補到手時，文件寫的「同一行指令補上」必須真的跑得動。

    第一次回溯已把 `handwritten` 登錄成缺席，而版本是 append-only——原本補件會
    直接撞 append-only 而失敗，也就是說那段文件描述的流程從來沒有被跑通過。
    缺席那一筆要保留（它是「當時真的沒有」這個事實），補件走新的 variant。
    """
    snapshot_dir, preserved_dir = replay_dirs
    out_root = tmp_path / "out"
    base = (
        "historical-replay", "--event", "測試颱風",
        "--snapshot-dir", str(snapshot_dir), "--preserved-dir", str(preserved_dir),
    )
    assert _cli(env, out_root, *base) == 0
    run_id = "VAL-REPLAY-測試颱風-01"
    assert [
        v for v in pv.list_versions(run_id, db_path=env)
        if v["side"] == pv.SIDE_MANUAL and v["presence"] == pv.PRESENCE_ABSENT
    ]

    manual_dir = tmp_path / "manual"
    manual_dir.mkdir()
    (manual_dir / "seq_01.md").write_text(
        PRESERVED.replace("蘭嶼鄉停止上班", "蘭嶼鄉、綠島鄉停止上班"), encoding="utf-8",
    )
    assert _cli(
        env, out_root, *base, "--manual-dir", str(manual_dir),
        "--manual-author", "承辦A",
        "--manual-started-at", "2026-09-01T17:00:00+08:00",
        "--manual-completed-at", "2026-09-01T17:40:00+08:00",
    ) == 0

    manual = {
        v["variant"]: v for v in pv.list_versions(run_id, db_path=env)
        if v["side"] == pv.SIDE_MANUAL
    }
    assert manual["handwritten"]["presence"] == pv.PRESENCE_ABSENT, "缺席事實要保留"
    assert manual["handwritten-backfill"]["presence"] == pv.PRESENCE_PRESENT
    assert manual["handwritten-backfill"]["duration_ms"] == 40 * 60 * 1000
    comparable = [
        c for c in pv.list_comparisons(run_id, db_path=env)
        if c["pair_kind"] == "manual_vs_ai" and c["comparable"]
    ]
    assert comparable, "補件後人工×AI 必須真的比得出來"
