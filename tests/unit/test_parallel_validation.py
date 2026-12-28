"""平行驗證服務（`backend/services/parallel_validation.py`）單元測試（階段 9）。

正向與失敗路徑一起放。**失敗路徑是本階段的主要交付物之一**——本階段要防的
不是「程式壞掉」，是「程式好好的、但產出的結論是假的」：把回溯講成平行測試、
用一份空的人工版比出「零差異」、事後偷偷換掉資料截止時間。
這些在正向測試裡永遠看不出來。
"""
from __future__ import annotations

import json

import pytest

from backend.services import parallel_validation as pv
from backend.services import validation_report


@pytest.fixture()
def db_path(tmp_path):
    return tmp_path / "validation.sqlite"


BASELINE = """# 處置報告(第一報-18時)

前言一句。

## 壹、災情簡要

### 上班、上課情形
人事處：蘭嶼鄉停止上班。
### 人員傷亡情形：無

## 參、災害基本資料

### 風速

| 地區 | 平均風力或陣風（級） |
|---|---|
| 長濱漁港 | 平均風7級 |
| 綠島鄉 | 平均風5級 |
"""

CANDIDATE = """# 處置報告(第一報-18時)

前言一句。

## 壹、災情簡要

### 上班、上課情形
人事處：蘭嶼鄉、綠島鄉停止上班。

## 參、災害基本資料

### 風速

| 地區 | 平均風力或陣風（級） |
|---|---|
| 長濱漁港 | 平均風7級 |
| 綠島鄉 | 平均風5級 |
| 蘭嶼 | 平均風5級 |
"""


# ── 純函式：四類判定 ────────────────────────────────────────────


def test_compare_fields_produces_all_four_verdicts():
    findings = pv.compare_fields(BASELINE, CANDIDATE)
    summary = pv.summarize_findings(findings)
    counts = summary["counts"]
    assert counts[pv.VERDICT_SAME] > 0, "兩份共有且相同的欄位應該被判成相同"
    assert counts[pv.VERDICT_DIFFERENT] >= 1, "人事處那一行內容不同"
    assert counts[pv.VERDICT_MISSING] >= 1, "『人員傷亡情形』整節在受測方不存在"
    assert counts[pv.VERDICT_EXTRA] >= 1, "受測方多了『蘭嶼』那一列"
    assert counts[pv.VERDICT_NOT_COMPARABLE] == 0


def test_summarize_findings_does_not_expose_a_similarity_rate():
    """刻意不提供相同率：分母的選擇會改變結論，藏在一個數字裡就是誤導。"""
    summary = pv.summarize_findings(pv.compare_fields(BASELINE, CANDIDATE))
    assert "rate" not in json.dumps(summary)
    assert "percent" not in json.dumps(summary)


def test_summarize_findings_chapter_totals_add_up():
    findings = pv.compare_fields(BASELINE, CANDIDATE)
    summary = pv.summarize_findings(findings)
    assert sum(item["total"] for item in summary["chapters"]) == summary["total"]
    assert summary["total"] == len(findings)


def test_identical_documents_yield_only_same():
    summary = pv.summarize_findings(pv.compare_fields(BASELINE, BASELINE))
    assert summary["counts"][pv.VERDICT_DIFFERENT] == 0
    assert summary["counts"][pv.VERDICT_MISSING] == 0
    assert summary["counts"][pv.VERDICT_EXTRA] == 0
    assert summary["counts"][pv.VERDICT_SAME] == summary["total"]


def test_compare_structures_reports_chapter_level_differences():
    structure = pv.compare_structures(BASELINE, "## 捌、支援縣市應變處理情形\n\n無\n")
    assert "壹" in structure["chapters_only_in_baseline"]
    assert "捌" in structure["chapters_only_in_candidate"]
    assert structure["chapter_order_identical"] is False


# ── 模式：不得把回溯講成平行測試 ────────────────────────────────


def test_mode_label_rejects_unknown_mode():
    with pytest.raises(pv.ValidationError):
        pv.mode_label("real_world_parallel_test")


def test_assert_mode_claim_rejects_live_parallel_without_manual_version():
    versions = [
        {"side": pv.SIDE_AI, "presence": pv.PRESENCE_PRESENT,
         "author_kind": pv.AUTHOR_SYSTEM},
        {"side": pv.SIDE_MANUAL, "presence": pv.PRESENCE_ABSENT,
         "author_kind": pv.AUTHOR_HUMAN},
    ]
    with pytest.raises(pv.ValidationError, match="缺少人工版"):
        pv.assert_mode_claim(pv.MODE_LIVE_PARALLEL, versions)


def test_assert_mode_claim_rejects_machine_generated_manual_side():
    """把系統再跑一次叫成「人工版」是最沒有價值也最容易發生的自欺。"""
    versions = [
        {"side": pv.SIDE_MANUAL, "presence": pv.PRESENCE_PRESENT,
         "author_kind": pv.AUTHOR_SYSTEM,
         "started_at": "2026-07-10T18:00:00+08:00",
         "completed_at": "2026-07-10T18:40:00+08:00"},
        {"side": pv.SIDE_AI, "presence": pv.PRESENCE_PRESENT,
         "author_kind": pv.AUTHOR_SYSTEM},
    ]
    with pytest.raises(pv.ValidationError, match="author_kind"):
        pv.assert_mode_claim(pv.MODE_LIVE_PARALLEL, versions)


def test_assert_mode_claim_rejects_manual_side_without_timing():
    versions = [
        {"side": pv.SIDE_MANUAL, "presence": pv.PRESENCE_PRESENT,
         "author_kind": pv.AUTHOR_HUMAN},
        {"side": pv.SIDE_AI, "presence": pv.PRESENCE_PRESENT,
         "author_kind": pv.AUTHOR_SYSTEM},
    ]
    with pytest.raises(pv.ValidationError, match="計時"):
        pv.assert_mode_claim(pv.MODE_LIVE_PARALLEL, versions)


def _complete_parallel_versions():
    return [
        {"side": pv.SIDE_MANUAL, "presence": pv.PRESENCE_PRESENT,
         "author_kind": pv.AUTHOR_HUMAN,
         "registration_kind": pv.REGISTRATION_DRILL_MANUAL,
         "started_at": "2026-07-10T18:00:00+08:00",
         "completed_at": "2026-07-10T18:40:00+08:00"},
        {"side": pv.SIDE_AI, "presence": pv.PRESENCE_PRESENT,
         "author_kind": pv.AUTHOR_SYSTEM,
         "started_at": "2026-07-10T18:00:00+08:00",
         "completed_at": "2026-07-10T18:00:12+08:00"},
    ]


def test_assert_mode_claim_accepts_complete_live_parallel():
    pv.assert_mode_claim(pv.MODE_LIVE_PARALLEL, _complete_parallel_versions())


def test_assert_mode_claim_requires_manual_side_from_a_record_form():
    """階段 10 H-01：author_kind 與時間都是呼叫端可以自己填的字串。

    只驗那兩個欄位，等於「不可代填」只對 `drill-manual` 那道正門成立；
    通用的 `register` 指令可以直接偽造一份人工版。
    """
    versions = _complete_parallel_versions()
    versions[0]["registration_kind"] = pv.REGISTRATION_DIRECT
    with pytest.raises(pv.ValidationError, match="不是由人工紀錄表登錄的"):
        pv.assert_mode_claim(pv.MODE_LIVE_PARALLEL, versions)


def test_assert_mode_claim_requires_ai_side_timing():
    """階段 9 外部程式審查 H-02：AI 端沒有計時，「AI 比人快」那個數字就不存在。"""
    versions = _complete_parallel_versions()
    versions[1].pop("started_at")
    with pytest.raises(pv.ValidationError, match="AI 版缺少開始或完成時間"):
        pv.assert_mode_claim(pv.MODE_LIVE_PARALLEL, versions)


def test_assert_mode_claim_requires_ai_side_to_be_system_authored():
    """第二份人工稿不得被登錄成 AI 版。"""
    versions = _complete_parallel_versions()
    versions[1]["author_kind"] = pv.AUTHOR_HUMAN
    with pytest.raises(pv.ValidationError, match="AI 版的 author_kind"):
        pv.assert_mode_claim(pv.MODE_LIVE_PARALLEL, versions)


def test_assert_mode_claim_requires_a_usable_manual_vs_ai_comparison():
    """兩邊版本都在、卻沒有一組比得出來，說「做過平行驗證」是把有資料講成有結論。"""
    versions = _complete_parallel_versions()
    unusable = [{"pair_kind": "manual_vs_ai", "comparable": 0}]
    with pytest.raises(pv.ValidationError, match="沒有任何一組可比"):
        pv.assert_mode_claim(pv.MODE_LIVE_PARALLEL, versions, unusable)

    usable = [{"pair_kind": "manual_vs_ai", "comparable": 1}]
    pv.assert_mode_claim(pv.MODE_LIVE_PARALLEL, versions, usable)


def test_drill_mode_is_held_to_the_same_bar_as_live_parallel():
    """階段 10：`drill` 在本專案的定義就是人工×AI 平行演練。

    改這條之前，可以建立一個**根本沒有人工版**的 `drill`，而它的對外標籤仍然是
    「模擬演練」——聽起來就像真的有人做過一次。缺人工版的重跑要用
    `historical_replay`，那個模式的標籤才誠實。
    """
    versions = [
        {"side": pv.SIDE_AI, "presence": pv.PRESENCE_PRESENT,
         "author_kind": pv.AUTHOR_SYSTEM,
         "started_at": "2026-07-10T18:00:00+08:00",
         "completed_at": "2026-07-10T18:00:12+08:00"},
    ]
    with pytest.raises(pv.ValidationError, match="模擬演練"):
        pv.assert_mode_claim(pv.MODE_DRILL, versions)

    pv.assert_mode_claim(pv.MODE_DRILL, _complete_parallel_versions())


def test_historical_replay_mode_has_no_extra_requirements():
    """回溯模式不強制人工版存在——那正是它與平行測試的差別。"""
    pv.assert_mode_claim(pv.MODE_HISTORICAL_REPLAY, [])


# ── 建立驗證：截止時間必須先鎖 ──────────────────────────────────


def test_create_run_requires_data_cutoff(db_path):
    with pytest.raises(pv.ValidationError, match="data_cutoff"):
        pv.create_run(
            "VAL-X", mode=pv.MODE_HISTORICAL_REPLAY, data_cutoff=None,
            db_path=db_path,
        )


def test_create_run_rejects_unknown_mode(db_path):
    with pytest.raises(pv.ValidationError):
        pv.create_run(
            "VAL-X", mode="parallel_test", data_cutoff="2026-07-10T18:00:00+08:00",
            db_path=db_path,
        )


def test_create_run_is_idempotent_for_same_cutoff(db_path):
    kwargs = dict(
        mode=pv.MODE_HISTORICAL_REPLAY,
        data_cutoff="2026-07-10T18:00:00+08:00",
        db_path=db_path,
    )
    assert pv.create_run("VAL-A", **kwargs) == "VAL-A"
    assert pv.create_run("VAL-A", **kwargs) == "VAL-A"


def test_create_run_refuses_to_change_locked_cutoff(db_path):
    """鎖定之後換截止時間＝偷偷換掉比對前提。要換就另開一次驗證。"""
    pv.create_run(
        "VAL-A", mode=pv.MODE_HISTORICAL_REPLAY,
        data_cutoff="2026-07-10T18:00:00+08:00", db_path=db_path,
    )
    with pytest.raises(pv.ValidationError, match="已鎖定"):
        pv.create_run(
            "VAL-A", mode=pv.MODE_HISTORICAL_REPLAY,
            data_cutoff="2026-07-11T00:00:00+08:00", db_path=db_path,
        )


# ── 版本登錄 ────────────────────────────────────────────────────


def _register(run_id, **kwargs):
    """測試用包裝：自動補上 `_make_run` 那組事件／報次宣告。

    `register_version` 現在要求版本宣告它屬於哪一事件、哪一報，並與驗證鎖定的值
    核對（階段 9 外部程式審查 H-03）。測試每個呼叫點各自重複那兩個參數只是噪音，
    真正要驗守門的測試另外直接呼叫 `pv.register_version`。
    """
    kwargs.setdefault("event_key", "測試事件")
    kwargs.setdefault("report_seq", 1)
    kwargs.setdefault("db_path", None)
    return pv.register_version(run_id, **kwargs)


def _make_run(db_path, run_id="VAL-A", mode=pv.MODE_HISTORICAL_REPLAY):
    return pv.create_run(
        run_id, mode=mode, event_key="測試事件", report_seq=1,
        data_cutoff="2026-07-10T18:00:00+08:00", cutoff_source="test",
        db_path=db_path,
    )


def test_register_version_records_both_sides_timings(db_path):
    run_id = _make_run(db_path)
    _register(
        run_id, side=pv.SIDE_MANUAL, variant="handwritten", content=BASELINE,
        author_kind=pv.AUTHOR_HUMAN,
        started_at="2026-07-10T17:00:00+08:00",
        completed_at="2026-07-10T17:45:00+08:00",
        db_path=db_path,
    )
    _register(
        run_id, side=pv.SIDE_AI, variant="pipeline", content=CANDIDATE,
        author_kind=pv.AUTHOR_SYSTEM,
        started_at="2026-07-10T18:00:00+08:00",
        completed_at="2026-07-10T18:02:00+08:00",
        db_path=db_path,
    )
    versions = {v["side"]: v for v in pv.list_versions(run_id, db_path=db_path)}
    assert versions[pv.SIDE_MANUAL]["duration_ms"] == 45 * 60 * 1000
    assert versions[pv.SIDE_AI]["duration_ms"] == 2 * 60 * 1000


def test_register_version_rejects_empty_content_when_present(db_path):
    """空內容登錄成「有」，會被比成整片缺漏——一個看起來很嚴重、實際不成立的結論。"""
    run_id = _make_run(db_path)
    with pytest.raises(pv.ValidationError, match="不得為空"):
        _register(
            run_id, side=pv.SIDE_MANUAL, variant="handwritten", content="   ",
            db_path=db_path,
        )


def test_register_version_requires_reason_when_absent(db_path):
    run_id = _make_run(db_path)
    with pytest.raises(pv.ValidationError, match="absent_reason"):
        _register(
            run_id, side=pv.SIDE_MANUAL, variant="handwritten",
            presence=pv.PRESENCE_ABSENT, db_path=db_path,
        )


def test_register_version_is_append_only(db_path):
    run_id = _make_run(db_path)
    _register(
        run_id, side=pv.SIDE_AI, variant="pipeline", content=BASELINE,
        db_path=db_path,
    )
    # 同內容重登錄＝冪等（重跑腳本不該炸）
    _register(
        run_id, side=pv.SIDE_AI, variant="pipeline", content=BASELINE,
        db_path=db_path,
    )
    # 換內容＝想改證據，擋下
    with pytest.raises(pv.ValidationError, match="append-only"):
        _register(
            run_id, side=pv.SIDE_AI, variant="pipeline", content=CANDIDATE,
            db_path=db_path,
        )


def test_register_version_rejects_unknown_run(db_path):
    with pytest.raises(pv.ValidationError, match="驗證不存在"):
        _register(
            "VAL-NOPE", side=pv.SIDE_AI, variant="pipeline", content=BASELINE,
            db_path=db_path,
        )


def test_register_version_rejects_unknown_side(db_path):
    run_id = _make_run(db_path)
    with pytest.raises(pv.ValidationError):
        _register(
            run_id, side="robot", variant="x", content=BASELINE, db_path=db_path,
        )


# ── 比對落地 ────────────────────────────────────────────────────


def test_run_comparison_persists_findings(db_path):
    run_id = _make_run(db_path)
    baseline = _register(
        run_id, side=pv.SIDE_MANUAL, variant="handwritten", content=BASELINE,
        author_kind=pv.AUTHOR_HUMAN, db_path=db_path,
    )
    candidate = _register(
        run_id, side=pv.SIDE_AI, variant="pipeline", content=CANDIDATE,
        author_kind=pv.AUTHOR_SYSTEM, db_path=db_path,
    )
    record = pv.run_comparison(
        run_id, baseline_version_id=baseline, candidate_version_id=candidate,
        db_path=db_path,
    )
    assert record["comparable"] == 1
    assert record["pair_kind"] == "manual_vs_ai"
    stored = pv.list_findings(record["comparison_id"], db_path=db_path)
    total = (
        record["same_count"] + record["different_count"]
        + record["missing_count"] + record["extra_count"]
    )
    assert len(stored) == total, "落地筆數必須等於四類計數之和"
    assert pv.get_run(run_id, db_path=db_path)["status"] == pv.STATUS_COMPARED


def test_run_comparison_with_absent_side_is_not_comparable_not_zero_diff(db_path):
    """**本階段最重要的一條**：缺席的一邊不得被比成「零差異」或「整片缺漏」。"""
    run_id = _make_run(db_path)
    manual = _register(
        run_id, side=pv.SIDE_MANUAL, variant="handwritten",
        presence=pv.PRESENCE_ABSENT, absent_reason="本事件未保存人工版",
        db_path=db_path,
    )
    ai = _register(
        run_id, side=pv.SIDE_AI, variant="pipeline", content=CANDIDATE,
        db_path=db_path,
    )
    record = pv.run_comparison(
        run_id, baseline_version_id=manual, candidate_version_id=ai, db_path=db_path,
    )
    assert record["comparable"] == 0
    assert record["same_count"] == 0
    assert record["different_count"] == 0
    assert record["missing_count"] == 0
    assert record["extra_count"] == 0
    assert record["not_comparable_count"] == 1
    assert "未保存人工版" in record["not_comparable_reason"]
    assert pv.list_findings(record["comparison_id"], db_path=db_path) == []


def test_run_comparison_rejects_unknown_version(db_path):
    run_id = _make_run(db_path)
    ai = _register(
        run_id, side=pv.SIDE_AI, variant="pipeline", content=CANDIDATE,
        db_path=db_path,
    )
    with pytest.raises(pv.ValidationError, match="找不到版本"):
        pv.run_comparison(
            run_id, baseline_version_id="VAL-A::manual::nope",
            candidate_version_id=ai, db_path=db_path,
        )


# ── 人工介入與最終核可 ──────────────────────────────────────────


def test_record_intervention_requires_reason(db_path):
    run_id = _make_run(db_path)
    with pytest.raises(pv.ValidationError, match="reason"):
        pv.record_intervention(
            run_id, intervention_type="correction", reason="  ", db_path=db_path,
        )


def test_record_intervention_rejects_unknown_type(db_path):
    run_id = _make_run(db_path)
    with pytest.raises(pv.ValidationError):
        pv.record_intervention(
            run_id, intervention_type="whatever", reason="因為", db_path=db_path,
        )


def test_record_intervention_persists(db_path, monkeypatch, tmp_path):
    monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(tmp_path / "ledger.json"))
    run_id = _make_run(db_path)
    pv.record_intervention(
        run_id, intervention_type="source_fix", actor="承辦A",
        target="陸章一、人命傷亡", reason="看板來源列填錯，回源頭訂正後重產",
        db_path=db_path,
    )
    rows = pv.list_interventions(run_id, db_path=db_path)
    assert len(rows) == 1
    assert rows[0]["reason"].startswith("看板來源列填錯")
    assert rows[0]["intervention_type"] == "source_fix"


def test_record_decision_requires_reason_for_rejection(db_path):
    run_id = _make_run(db_path)
    with pytest.raises(pv.ValidationError, match="理由"):
        pv.record_decision(run_id, decision="rejected", db_path=db_path)


def test_record_decision_rejects_unknown_decision(db_path):
    run_id = _make_run(db_path)
    with pytest.raises(pv.ValidationError):
        pv.record_decision(run_id, decision="approved_probably", db_path=db_path)


def test_record_decision_not_submitted_is_legal(db_path, monkeypatch, tmp_path):
    """正式簽核流程尚未上線時，`not_submitted` 才是誠實的答案。"""
    monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(tmp_path / "ledger.json"))
    run_id = _make_run(db_path)
    pv.record_decision(run_id, decision="not_submitted", db_path=db_path)
    run = pv.get_run(run_id, db_path=db_path)
    assert run["final_decision"] == "not_submitted"
    assert run["status"] == pv.STATUS_CLOSED


def test_intervention_survives_audit_ledger_failure(db_path, monkeypatch, tmp_path):
    """帳本是第二份紀錄；它壞掉不得讓主紀錄消失（失敗路徑）。"""
    monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(tmp_path / "ledger.json"))
    run_id = _make_run(db_path)

    from backend.services import audit_events

    def _boom(*args, **kwargs):
        raise RuntimeError("ledger down")

    monkeypatch.setattr(audit_events, "record_human_modification", _boom)
    pv.record_intervention(
        run_id, intervention_type="annotation", reason="測試帳本故障", db_path=db_path,
    )
    assert len(pv.list_interventions(run_id, db_path=db_path)) == 1


# ── 跨驗證統計 ──────────────────────────────────────────────────


def test_summarize_runs_groups_by_mode_and_gives_no_total(db_path):
    runs = [
        {"validation_run_id": "A", "mode": pv.MODE_HISTORICAL_REPLAY},
        {"validation_run_id": "B", "mode": pv.MODE_DRILL},
    ]
    comparisons = [
        {"validation_run_id": "A", "comparable": 1, "same_count": 10,
         "different_count": 2, "missing_count": 1, "extra_count": 0},
        {"validation_run_id": "B", "comparable": 0},
    ]
    summary = pv.summarize_runs(runs, comparisons)
    by_mode = {item["mode"]: item for item in summary["by_mode"]}
    assert by_mode[pv.MODE_HISTORICAL_REPLAY]["same_fields"] == 10
    assert by_mode[pv.MODE_DRILL]["not_comparable_count"] == 1
    assert by_mode[pv.MODE_DRILL]["same_fields"] == 0
    assert "total" not in summary


def test_digest_files_changes_when_input_changes(tmp_path):
    first = tmp_path / "a.json"
    first.write_text('{"x": 1}', encoding="utf-8")
    before = pv.digest_files([first])["digest"]
    first.write_text('{"x": 2}', encoding="utf-8")
    assert pv.digest_files([first])["digest"] != before


def test_digest_files_records_unreadable_input_instead_of_skipping(tmp_path):
    """讀不到的檔要影響指紋，否則兩份不同的輸入會算出同一個指紋。"""
    missing = tmp_path / "nope.json"
    result = pv.digest_files([missing])
    assert result["file_count"] == 1
    assert result["files"][0]["sha256"] is None
    assert "error" in result["files"][0]


# ── 產出：去識別化與自洽檢查 ────────────────────────────────────


def test_public_excerpt_redacts_before_truncating():
    text = "聯絡電話 0912-345-678，請儘速處理，並通知相關單位配合辦理後續事宜。"
    excerpt = validation_report.public_excerpt(text)
    assert "0912-345-678" not in excerpt
    assert len(excerpt) <= validation_report.VALUE_EXCERPT_LIMIT + 1


def test_public_excerpt_handles_none():
    assert validation_report.public_excerpt(None) == ""


# ── 宣稱守門必須真的接在產出路徑上 ──────────────────────────────
#
# 這幾條是針對「抽了 helper 讓它可測，卻沒有任何呼叫端」這個本專案踩過的坑
# （階段 3 外部複審）。少了它們，`assert_mode_claim` 整段刪掉仍然全綠。


def test_dossier_refuses_to_render_unsupported_live_parallel_claim(db_path):
    run_id = _make_run(db_path, run_id="VAL-LIVE", mode=pv.MODE_LIVE_PARALLEL)
    _register(
        run_id, side=pv.SIDE_AI, variant="pipeline", content=CANDIDATE,
        author_kind=pv.AUTHOR_SYSTEM, db_path=db_path,
    )
    _register(
        run_id, side=pv.SIDE_MANUAL, variant="handwritten",
        presence=pv.PRESENCE_ABSENT, absent_reason="沒有人工版",
        db_path=db_path,
    )
    with pytest.raises(pv.ValidationError, match="真實事件平行驗證"):
        pv.build_run_dossier(run_id, db_path=db_path)


def test_report_generation_blocked_for_unsupported_live_parallel_claim(
    db_path, tmp_path
):
    run_id = _make_run(db_path, run_id="VAL-LIVE2", mode=pv.MODE_LIVE_PARALLEL)
    _register(
        run_id, side=pv.SIDE_AI, variant="pipeline", content=CANDIDATE,
        author_kind=pv.AUTHOR_SYSTEM, db_path=db_path,
    )
    with pytest.raises(pv.ValidationError):
        validation_report.write_report(
            run_id, out_root=tmp_path / "out", db_path=db_path,
        )
    assert not (tmp_path / "out" / run_id).exists(), "擋下來時不得留下半份產物"


def test_dossier_allows_historical_replay_without_manual_side(db_path):
    """回溯模式沒有人工版是正常的——守門不得誤擋它。"""
    run_id = _make_run(db_path, run_id="VAL-REPLAY-OK")
    _register(
        run_id, side=pv.SIDE_AI, variant="pipeline", content=CANDIDATE,
        author_kind=pv.AUTHOR_SYSTEM, db_path=db_path,
    )
    dossier = pv.build_run_dossier(run_id, db_path=db_path)
    assert dossier["mode_label"] == "歷史回溯驗證"


def test_findings_csv_omits_values_for_identical_fields(db_path, tmp_path):
    """進版控的產物不得夾帶「相同」欄位的內容（輸入是刻意 gitignore 的真實資料）。"""
    run_id = _make_run(db_path, run_id="VAL-CSV")
    baseline = _register(
        run_id, side=pv.SIDE_MANUAL, variant="handwritten", content=BASELINE,
        author_kind=pv.AUTHOR_HUMAN, db_path=db_path,
    )
    candidate = _register(
        run_id, side=pv.SIDE_AI, variant="pipeline", content=CANDIDATE,
        author_kind=pv.AUTHOR_SYSTEM, db_path=db_path,
    )
    record = pv.run_comparison(
        run_id, baseline_version_id=baseline, candidate_version_id=candidate,
        db_path=db_path,
    )
    csv_path = tmp_path / "findings.csv"
    rows = validation_report.write_findings_csv(csv_path, run_id, db_path=db_path)

    import csv as _csv

    with open(csv_path, encoding="utf-8-sig", newline="") as handle:
        parsed = list(_csv.DictReader(handle))
    assert len(parsed) == rows, "每一列都要輸出，否則筆數與 manifest 對不上"
    same_rows = [r for r in parsed if r["verdict"] == pv.VERDICT_SAME]
    assert same_rows
    assert all(
        r["baseline_excerpt"] == validation_report.SAME_VALUE_PLACEHOLDER
        for r in same_rows
    )
    # 相同欄位的原文（「平均風7級」兩邊都有）不得出現在檔案裡
    assert "平均風7級" not in csv_path.read_text(encoding="utf-8-sig")
    # 但差異欄位仍然看得到內容，否則報告沒有用
    diff_rows = [r for r in parsed if r["verdict"] != pv.VERDICT_SAME]
    assert any(r["baseline_excerpt"] or r["candidate_excerpt"] for r in diff_rows)
    assert record["same_count"] == len(same_rows)


def test_findings_csv_uses_lf_so_checksums_survive_a_fresh_checkout(db_path, tmp_path):
    """產出、儲存、checkout 三者的位元組必須相同，checksum 才有意義。

    repo 的 `.gitattributes` 是 `* text=auto eol=lf`：Windows 上寫出的 CRLF 會被存成
    LF，於是別台機器 checkout 出來的檔案與產生當下算的 SHA-256 對不上，
    `check_report` 在 CI 上必定紅燈——而且失敗訊息會寫「疑似手改」，指向錯誤的方向。
    """
    run_id = _make_run(db_path, run_id="VAL-EOL")
    baseline = _register(
        run_id, side=pv.SIDE_MANUAL, variant="handwritten", content=BASELINE,
        db_path=db_path,
    )
    candidate = _register(
        run_id, side=pv.SIDE_AI, variant="pipeline", content=CANDIDATE,
        db_path=db_path,
    )
    pv.run_comparison(
        run_id, baseline_version_id=baseline, candidate_version_id=candidate,
        db_path=db_path,
    )
    written = validation_report.write_report(
        run_id, out_root=tmp_path / "out", db_path=db_path,
    )
    out_dir = tmp_path / "out" / run_id
    for name in written["files"]:
        assert b"\r\n" not in (out_dir / name).read_bytes(), (
            f"{name} 含 CRLF；git 會把它正規化成 LF，checksums 之後就對不上"
        )


# ── 外部程式審查後修：核可守門與空值語意 ───────────────────────


def test_confirmed_none_and_blank_are_not_the_same_field(db_path):
    """H-08 在比對層的表現：人工寫「無」、AI 留空，必須判「不同」。

    判成「相同」就是把 AI 漏填包裝成「兩份一致」——這正是階段 5
    `no_data_placeholder` 在防的同一件事。
    """
    manual = "## 陸、災情統計\n\n### 一、人命傷亡\n\n| 類別 | 內容 |\n|---|---|\n| 死亡 | 無 |\n"
    ai = "## 陸、災情統計\n\n### 一、人命傷亡\n\n| 類別 | 內容 |\n|---|---|\n| 死亡 |  |\n"
    verdicts = {
        finding["field_key"]: finding["verdict"]
        for finding in pv.compare_fields(manual, ai)
    }
    target = [key for key in verdicts if key.endswith("|死亡|內容")]
    assert target, verdicts
    assert verdicts[target[0]] == pv.VERDICT_DIFFERENT


def test_duplicate_keys_are_reported_not_comparable(db_path, monkeypatch):
    """H-07 最後一道防線：真的撞鍵時那幾格判「不可比」，不得判「相同」。"""
    from backend.services import report_structure as rs

    original = rs.extract_fields
    monkeypatch.setattr(rs, "extract_fields", lambda text: original(text) * 2)
    findings = pv.compare_fields(BASELINE, BASELINE)
    assert findings
    assert all(f["verdict"] == pv.VERDICT_NOT_COMPARABLE for f in findings)


def test_decision_approved_rejected_before_any_comparison(db_path):
    """H-11：沒有比過就核可，等於蓋章在一份還沒有內容的結論上。"""
    run_id = _make_run(db_path, run_id="VAL-APPROVE-1")
    with pytest.raises(pv.ValidationError, match="尚未進入 compared"):
        pv.record_decision(
            run_id, decision="approved", decided_by="主管A",
            reason="看過了", db_path=db_path,
        )


def _compared_run(db_path, run_id):
    _make_run(db_path, run_id=run_id)
    baseline = _register(
        run_id, side=pv.SIDE_MANUAL, variant="handwritten", content=BASELINE,
        author_kind=pv.AUTHOR_HUMAN, db_path=db_path,
    )
    candidate = _register(
        run_id, side=pv.SIDE_AI, variant="pipeline", content=CANDIDATE,
        author_kind=pv.AUTHOR_SYSTEM, db_path=db_path,
    )
    pv.run_comparison(
        run_id, baseline_version_id=baseline, candidate_version_id=candidate,
        db_path=db_path,
    )
    return run_id


def test_decision_approved_requires_decider_and_reason(db_path):
    run_id = _compared_run(db_path, "VAL-APPROVE-2")
    with pytest.raises(pv.ValidationError, match="未指定決定者"):
        pv.record_decision(run_id, decision="approved", reason="ok", db_path=db_path)
    with pytest.raises(pv.ValidationError, match="未填寫核可理由"):
        pv.record_decision(
            run_id, decision="approved", decided_by="主管A", db_path=db_path,
        )


def test_decision_approved_allowed_after_a_real_comparison(
    db_path, monkeypatch, tmp_path,
):
    monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(tmp_path / "ledger.json"))
    run_id = _compared_run(db_path, "VAL-APPROVE-3")
    pv.record_decision(
        run_id, decision="approved", decided_by="主管A",
        reason="逐欄差異已逐項確認", db_path=db_path,
    )
    assert pv.get_run(run_id, db_path=db_path)["final_decision"] == "approved"


def test_audit_ledger_records_the_real_previous_status(db_path, monkeypatch, tmp_path):
    """H-11 後半：稽核帳本的前態必須是真的，不是寫死的 `compared`。

    往 append-only 的稽核帳本塞一個假事實，比不記還糟——它會通過驗章。
    """
    monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(tmp_path / "ledger.json"))
    captured = {}

    from backend.services import audit_events

    def _capture(run_id, **kwargs):
        captured.update(kwargs)
        return {}

    monkeypatch.setattr(audit_events, "record_final_approval", _capture)
    run_id = _make_run(db_path, run_id="VAL-STATUS")
    assert pv.get_run(run_id, db_path=db_path)["status"] == pv.STATUS_OPEN
    pv.record_decision(run_id, decision="not_submitted", db_path=db_path)
    assert captured["before_status"] == pv.STATUS_OPEN


def test_register_version_rejects_mismatched_event_or_seq(db_path):
    """H-03：版本必須宣告並符合這次驗證鎖定的事件與報次。"""
    run_id = _make_run(db_path, run_id="VAL-BIND")
    with pytest.raises(pv.ValidationError, match="事件不符"):
        pv.register_version(
            run_id, side=pv.SIDE_AI, variant="pipeline", content=CANDIDATE,
            event_key="別的事件", report_seq=1, db_path=db_path,
        )
    with pytest.raises(pv.ValidationError, match="報次不符"):
        pv.register_version(
            run_id, side=pv.SIDE_AI, variant="pipeline", content=CANDIDATE,
            event_key="測試事件", report_seq=9, db_path=db_path,
        )
    with pytest.raises(pv.ValidationError, match="未宣告"):
        pv.register_version(
            run_id, side=pv.SIDE_AI, variant="pipeline", content=CANDIDATE,
            db_path=db_path,
        )


def test_register_version_checks_cutoff_and_digest_when_declared(db_path):
    """截止時間與快照指紋是「宣告了就必須對」——見 `_assert_belongs_to_run` 的說明。"""
    run_id = pv.create_run(
        "VAL-BIND2", mode=pv.MODE_HISTORICAL_REPLAY, event_key="測試事件",
        report_seq=1, data_cutoff="2026-07-10T18:00:00+08:00",
        snapshot_digest="abc123", db_path=db_path,
    )
    with pytest.raises(pv.ValidationError, match="資料截止時間不符"):
        pv.register_version(
            run_id, side=pv.SIDE_AI, variant="pipeline", content=CANDIDATE,
            event_key="測試事件", report_seq=1,
            data_cutoff="2026-07-11T00:00:00+08:00", db_path=db_path,
        )
    with pytest.raises(pv.ValidationError, match="輸入快照指紋不符"):
        pv.register_version(
            run_id, side=pv.SIDE_AI, variant="pipeline", content=CANDIDATE,
            event_key="測試事件", report_seq=1, snapshot_digest="deadbeef",
            db_path=db_path,
        )
    # 不宣告這兩者仍可登錄（只有回溯路徑握有輸入檔，見服務層說明的已知邊界）
    pv.register_version(
        run_id, side=pv.SIDE_AI, variant="pipeline", content=CANDIDATE,
        event_key="測試事件", report_seq=1, db_path=db_path,
    )


def test_rerunning_a_comparison_replaces_it_instead_of_duplicating(db_path):
    """H-06：重跑同一組版本不得讓比對筆數與 findings 翻倍。

    先前每次比對都給新的隨機 id 並無條件 append，於是同一行 `historical-replay`
    跑兩次，證據摘要的欄位數就變兩倍；而「可重現」測試只比了版本雜湊，數不出來。
    """
    run_id = _make_run(db_path, run_id="VAL-IDEMPOTENT")
    baseline = _register(
        run_id, side=pv.SIDE_MANUAL, variant="handwritten", content=BASELINE,
        db_path=db_path,
    )
    candidate = _register(
        run_id, side=pv.SIDE_AI, variant="pipeline", content=CANDIDATE,
        db_path=db_path,
    )
    first = pv.run_comparison(
        run_id, baseline_version_id=baseline, candidate_version_id=candidate,
        db_path=db_path,
    )
    second = pv.run_comparison(
        run_id, baseline_version_id=baseline, candidate_version_id=candidate,
        db_path=db_path,
    )
    assert first["comparison_id"] == second["comparison_id"]
    assert len(pv.list_comparisons(run_id, db_path=db_path)) == 1
    assert len(pv.list_findings(first["comparison_id"], db_path=db_path)) == (
        first["same_count"] + first["different_count"]
        + first["missing_count"] + first["extra_count"]
        + first["not_comparable_count"]
    )


# ── 階段 10：自比守門與正式產報證據併入 ────────────────────────


def test_run_comparison_refuses_self_comparison(db_path):
    """自比必然「零差異」，而那筆結果會讓模式宣稱守門誤判為「有一組可比的比對」。"""
    run_id = _make_run(db_path, run_id="VAL-SELF")
    version = _register(
        run_id, side=pv.SIDE_AI, variant="pipeline", content=BASELINE,
        author_kind=pv.AUTHOR_SYSTEM, db_path=db_path,
    )
    with pytest.raises(pv.ValidationError, match="不得自比"):
        pv.run_comparison(
            run_id, baseline_version_id=version, candidate_version_id=version,
            db_path=db_path,
        )


def test_pipeline_evidence_marks_missing_metrics_as_absent_not_zero(db_path):
    """查不到量測列時要說「查無」，不是報一堆 0——0 會被讀成「跑了但沒攔到」。"""
    versions = [
        {"version_id": "V1", "side": pv.SIDE_AI, "run_id": "BOARD-NOPE-01"},
    ]
    evidence = pv.collect_pipeline_evidence(versions, db_path=db_path)
    assert len(evidence) == 1
    entry = evidence[0]
    assert entry["status"] == pv.EVIDENCE_ABSENT
    for block in ("rule_blocks", "fallback", "ai_hints", "final_approval"):
        assert entry[block]["status"] == pv.EVIDENCE_ABSENT
        assert entry[block]["reason"]


def test_pipeline_evidence_skips_versions_without_a_pipeline_run(db_path):
    versions = [
        {"version_id": "M1", "side": pv.SIDE_MANUAL, "run_id": None},
        {"version_id": "A1", "side": pv.SIDE_AI, "run_id": None},
    ]
    assert pv.collect_pipeline_evidence(versions, db_path=db_path) == []


def test_pipeline_evidence_marks_board_replay_checks_not_applicable(
    db_path, monkeypatch, tmp_path,
):
    """看板回溯路徑不含 A3／階段 5 檢核：那是「不適用」，不是「沒攔到」。"""
    monkeypatch.setenv("EOC_SQLITE_PATH", str(tmp_path / "metrics.sqlite"))
    from backend.services import run_metrics

    run_metrics.start_run(
        "BOARD-演練-02",
        run_kind=run_metrics.RUN_KIND_REPLAY,
        trigger_type="board_replay",
        event="演練",
        report_seq=2,
        collection_started_at="2026-09-02T09:00:00+08:00",
    )
    versions = [{"version_id": "A1", "side": pv.SIDE_AI, "run_id": "BOARD-演練-02"}]
    entry = pv.collect_pipeline_evidence(versions)[0]

    assert entry["status"] == pv.EVIDENCE_PRESENT
    assert entry["rule_blocks"]["status"] == pv.EVIDENCE_NOT_APPLICABLE
    assert entry["ai_hints"]["status"] == pv.EVIDENCE_NOT_APPLICABLE
    assert "不含" in entry["rule_blocks"]["reason"]
    # fallback 三桶仍然是實際量到的，分開呈現、不合併。
    assert entry["fallback"]["status"] == pv.EVIDENCE_PRESENT
    assert set(entry["fallback"]) >= {
        "fallback_used", "fallback_stale", "no_source_available", "sources",
    }
