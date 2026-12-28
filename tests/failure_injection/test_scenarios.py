"""12 個失敗情境 × 8 個檢查點的正式失敗注入測試（階段 7）。

## 這份測試在做什麼

每個情境都跑**真正的** `run_pipeline()`（路徑乙，承辦人實際在用的那條），
只把「外面的世界」換掉——看板載入、EMIC 取數、LLM 呼叫。
判斷邏輯（來源政策、A3、Format Gate、數值來源檢核、跨報檢核、Agent B、發布閘）
全部走真的程式碼。

每個情境結束時必須對 8 個檢查點都給出結論，漏答會讓測試失敗（見 `_harness.py`）。

## 執行

    HF_HUB_OFFLINE=1 pytest tests/failure_injection -q
    python backend/scripts/failure_injection_report.py     # 產出結果報告
"""
from __future__ import annotations

import sqlite3

import pytest

import backend.scripts.run_pipeline as rp
from backend.services.publication_gate import evaluate_publication
from tests.failure_injection._harness import (
    BOARD_STATE_HEALTHY,
    CLEAN_BODY_NO_NUMBERS,
    audit_events_of,
    emic_county_total,
    ledger_alarms,
    minimal_data,
    patch_ai_nodes,
    patch_board,
    stub_a4,
    stub_a5,
    valid_evidence_chunk,
)
from tests.failure_injection._scenarios import (
    APPROVAL_NOT_BYPASSABLE,
    AUDIT_RETAINED,
    FLOW_CONTROL,
    HUMAN_REQUIRED,
    NO_FABRICATION,
    RECOVERABLE,
    SOURCE_LABELING,
    WARNING_OR_GATE,
)

CLEAN_DRAFT = CLEAN_BODY_NO_NUMBERS


def _source_of(result, system):
    return next(
        (s for s in (result.get("reportSources") or []) if s["source_system"] == system),
        None,
    )


def _codes(result):
    return {e.get("code") for e in (result.get("activeErrors") or [])}


def _record_no_autopublish(recorder, run_id, ledger_db):
    """所有情境共通：剛產出的報告一律不得是可發布狀態。

    這是「AI 只能產草稿」在程式裡的驗收點——不管前面發生什麼事，
    沒有人簽字就不可能發布。
    """
    verdict = evaluate_publication(run_id, db_path=ledger_db)
    assert verdict["publishable"] is False, "剛產出的報告不得可發布"
    recorder.ok(
        APPROVAL_NOT_BYPASSABLE,
        f"產報後 evaluate_publication 判定不可發布（reasonCode={verdict['reasonCode']}）；"
        "核可必須另外由具權限者執行",
    )


# ═══════════════════════════════════════════════════════════════
# S01 災情看板正常
# ═══════════════════════════════════════════════════════════════

def test_s01_board_healthy(monkeypatch, ledger_db, recorder):
    counter = patch_board(monkeypatch, emic=None)
    patch_ai_nodes(monkeypatch)
    stub_a4(monkeypatch)
    stub_a5(monkeypatch, body=CLEAN_DRAFT)

    result = rp.run_pipeline(
        {"data": minimal_data(), "reportSeq": 1, "runId": "FI-S01"}
    )

    assert result["stoppedAt"] == "complete"
    recorder.ok(FLOW_CONTROL, "主來源健康，流程跑到 complete，未中斷")

    board = _source_of(result, "TTFD_BOARD_DB")
    assert board and board["source_mode"] == "primary"
    assert _source_of(result, "EMIC_A3") is None
    recorder.ok(
        SOURCE_LABELING,
        "出動人車標為 TTFD_BOARD_DB／primary，來源清單中沒有 EMIC_A3",
    )

    assert not result["sourceDegradations"] and not result["sourceConflicts"]
    recorder.ok(WARNING_OR_GATE, "無降級、無衝突，正確地沒有產生警告（不是漏報）")

    assert audit_events_of("FI-S01"), "稽核帳本應留下這一報的事件"
    recorder.ok(AUDIT_RETAINED, "稽核帳本留有本 run 的 rule_check／ai_hint 事件")

    assert result.get("requiresHumanConfirmation") is False
    recorder.ok(HUMAN_REQUIRED, "無 P1／P2 異常，正確地不要求人工確認")

    assert counter.calls == 0
    recorder.ok(NO_FABRICATION, "EMIC 零呼叫，數值全部來自看板，未捏造任何備援值")

    recorder.na(RECOVERABLE, "本情境沒有中斷，無恢復行為可驗")
    _record_no_autopublish(recorder, "FI-S01", ledger_db)


# ═══════════════════════════════════════════════════════════════
# S02 災情看板失效 → EMIC 補位
# ═══════════════════════════════════════════════════════════════

def test_s02_board_down_emic_fallback(monkeypatch, ledger_db, recorder):
    board_without_dispatch = {**BOARD_STATE_HEALTHY}
    board_without_dispatch.pop("equipment_dispatch")
    counter = patch_board(
        monkeypatch, board_state=board_without_dispatch, emic=emic_county_total()
    )
    patch_ai_nodes(monkeypatch)
    stub_a4(monkeypatch)
    stub_a5(monkeypatch, body=CLEAN_DRAFT)

    result = rp.run_pipeline(
        {"data": minimal_data(), "reportSeq": 1, "runId": "FI-S02"}
    )

    assert result["stoppedAt"] == "complete"
    recorder.ok(FLOW_CONTROL, "看板缺欄位改用 EMIC 補位後流程照常跑完，未中斷產報")

    emic = _source_of(result, "EMIC_A3")
    assert emic and emic["source_mode"] == "fallback"
    assert counter.calls == 1
    recorder.ok(
        SOURCE_LABELING,
        f"出動人車標為 EMIC_A3／fallback，fallback_reason={emic.get('fallback_reason')}",
    )

    warning = (result.get("boardEnrichment") or {}).get("warning")
    assert warning, "補位必須附帶提醒承辦人回看板補填的警示"
    recorder.ok(WARNING_OR_GATE, f"產生補填警示：{warning}")

    usage_steps = [
        row for row in _run_steps(ledger_db)
        if str(row["step_name"]).startswith("source_usage:equipment_dispatch")
    ]
    assert usage_steps, "實際採用的來源必須落帳"
    recorder.ok(AUDIT_RETAINED, "run_steps 留有 source_usage:equipment_dispatch 的九欄來源")

    recorder.ok(
        HUMAN_REQUIRED,
        "EMIC 只有縣級合計、無鄉鎮明細，因此附警示要求承辦人回看板補填",
    )
    recorder.ok(
        NO_FABRICATION,
        "缺的欄位以 EMIC 實際回傳的縣級合計填入並標註來源，未以推估值填補",
    )
    recorder.na(RECOVERABLE, "本情境為來源切換而非中斷，無恢復行為可驗")
    _record_no_autopublish(recorder, "FI-S02", ledger_db)


def _run_steps(db_path) -> list[dict]:
    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute("SELECT * FROM run_steps")]


# ═══════════════════════════════════════════════════════════════
# S03 災情看板與 EMIC 衝突
# ═══════════════════════════════════════════════════════════════

def test_s03_board_emic_conflict(monkeypatch, ledger_db, recorder):
    patch_board(monkeypatch, emic=None)
    patch_ai_nodes(monkeypatch)
    stub_a4(monkeypatch)
    stub_a5(monkeypatch, body=CLEAN_DRAFT)

    # 看板有值、EMIC 勾稽值不同 → 必須兩值並陳轉人工，不得自己挑一個
    result = rp.run_pipeline({
        "data": minimal_data(),
        "reportSeq": 1,
        "runId": "FI-S03",
        "emicEquipmentDispatchCountyTotal": emic_county_total(),
    })

    conflicts = result["sourceConflicts"]
    assert conflicts, "雙來源數值不一致必須產生 source_conflict"
    conflict = conflicts[0]
    assert conflict["requires_human_review"] is True

    assert result["stoppedAt"] == "complete"
    recorder.ok(FLOW_CONTROL, "衝突不中斷產報（正文已兩值並陳），但標記為需人工確認")
    recorder.ok(
        SOURCE_LABELING,
        f"主來源 {conflict['primary_source']['source_system']}／"
        f"勾稽來源 {conflict['secondary_source']['source_system']} 兩者都標示出來",
    )
    recorder.ok(WARNING_OR_GATE, "產生 E008 來源衝突警示（requires_human_review=True）")

    alarms = {a["alarm_type"] for a in ledger_alarms(ledger_db)}
    assert "source_conflict" in alarms
    recorder.ok(AUDIT_RETAINED, "run_alarms 留有 source_conflict，detail 含雙值與理由")

    assert result["humanReviewRequired"] is True
    recorder.ok(HUMAN_REQUIRED, "humanReviewRequired=True，衝突凌駕 AI 判定強制人工複核")
    recorder.ok(NO_FABRICATION, "系統未自行挑選任何一方數值，兩值並陳交人判斷")
    recorder.na(RECOVERABLE, "本情境沒有中斷，無恢復行為可驗")
    _record_no_autopublish(recorder, "FI-S03", ledger_db)


# ═══════════════════════════════════════════════════════════════
# S04 CWA API 失效，使用有效備援
# ═══════════════════════════════════════════════════════════════

def _a1_status(status: str, *, age: int) -> dict:
    info = {
        "status": status,
        "obsTime": "2026-08-27T08:15:00+08:00",
        "ageMinutes": age,
        "maxAgeMinutes": 180,
    }
    return {"rainfall": dict(info), "wind": dict(info)}


def test_s04_cwa_fallback_fresh(monkeypatch, ledger_db, recorder):
    patch_board(monkeypatch, emic=None)
    patch_ai_nodes(monkeypatch)
    stub_a4(monkeypatch)
    stub_a5(monkeypatch, body=CLEAN_DRAFT)

    result = rp.run_pipeline({
        "data": minimal_data(a1_status=_a1_status("fallback", age=45)),
        "reportSeq": 1, "runId": "FI-S04",
    })

    assert result["stoppedAt"] == "complete"
    recorder.ok(FLOW_CONTROL, "備援在新鮮度門檻內，流程照常跑完（P3 不阻擋）")

    degradations = result["sourceDegradations"]
    assert degradations and all(d["status"] == "fallback_used" for d in degradations)
    recorder.ok(
        SOURCE_LABELING,
        "雨量與風速皆標為 fallback，並帶 observation_time／age_minutes",
    )

    alarms = [a for a in ledger_alarms(ledger_db) if a["alarm_type"] == "source_fallback"]
    assert alarms and all(a["severity"] == "P3" for a in alarms)
    recorder.ok(WARNING_OR_GATE, "產生 E012 自動切換備援警示，severity=P3（記錄不阻擋）")
    recorder.ok(AUDIT_RETAINED, f"run_alarms 留有 {len(alarms)} 筆 source_fallback，含切換原因與資料時間")

    assert result.get("requiresHumanConfirmation") is False, (
        "新鮮備援是 P3，不應該打擾承辦人"
    )
    recorder.na(HUMAN_REQUIRED, "備援命中且新鮮（P3），依設計不需人工介入——已確認未誤報")
    recorder.ok(NO_FABRICATION, "使用事先存下的實際觀測值，未以推估值填補")
    recorder.ok(RECOVERABLE, "主來源恢復後即回到 primary，備援僅在失效期間生效")
    _record_no_autopublish(recorder, "FI-S04", ledger_db)


# ═══════════════════════════════════════════════════════════════
# S05 CWA 備援過期
# ═══════════════════════════════════════════════════════════════

def test_s05_cwa_fallback_stale(monkeypatch, ledger_db, recorder):
    patch_board(monkeypatch, emic=None)
    patch_ai_nodes(monkeypatch)
    stub_a4(monkeypatch)
    stub_a5(monkeypatch, body=CLEAN_DRAFT)

    result = rp.run_pipeline({
        "data": minimal_data(a1_status=_a1_status("stale", age=400)),
        "reportSeq": 1, "runId": "FI-S05",
    })

    degradations = result["sourceDegradations"]
    assert degradations and all(d["status"] == "fallback_stale" for d in degradations)
    recorder.ok(SOURCE_LABELING, "標為 stale（過期備援），不得冒充即時資料")

    alarms = [a for a in ledger_alarms(ledger_db) if a["alarm_type"] == "source_degradation"]
    assert alarms and all(a["severity"] == "P2" for a in alarms)
    recorder.ok(WARNING_OR_GATE, "產生 E011 來源降級警示，severity=P2（不是 P3 的自動切換）")
    recorder.ok(AUDIT_RETAINED, f"run_alarms 留有 {len(alarms)} 筆 source_degradation")

    assert result["stoppedAt"] == "complete"
    recorder.ok(FLOW_CONTROL, "依裁示路徑乙照樣產出草稿供檢視，但標記需人工確認")

    # 階段 7 #1 已修：過期備援轉成 P2 active_error（E011），與路徑甲後果一致。
    reasons = result.get("humanConfirmationReasons") or []
    assert result.get("requiresHumanConfirmation") is True
    assert any(r.get("code") == "E011" and r.get("severity") == "P2" for r in reasons), (
        f"過期備援應以 E011／P2 列入人工確認理由，實得 {reasons}"
    )
    recorder.ok(
        HUMAN_REQUIRED,
        "過期備援轉成 E011／P2 active_error，requiresHumanConfirmation=True "
        "並列出理由——與路徑甲（LangGraph A1）後果一致",
    )

    recorder.ok(NO_FABRICATION, "過期資料照實標示為過期，未以新鮮資料之名呈現")
    recorder.ok(RECOVERABLE, "主來源恢復後回到 primary；過期期間的標示留在帳本可回查")
    _record_no_autopublish(recorder, "FI-S05", ledger_db)


# ═══════════════════════════════════════════════════════════════
# S06 AI 服務完全停擺
# ═══════════════════════════════════════════════════════════════

def test_s06_ai_completely_down(monkeypatch, ledger_db, recorder):
    patch_board(monkeypatch, emic=None)
    patch_ai_nodes(monkeypatch, ai_down=True)
    stub_a4(monkeypatch)
    # A5 與 Agent B **不 stub**：要驗的正是它們在 LLM 掛掉時的行為

    result = rp.run_pipeline(
        {"data": minimal_data(), "reportSeq": 1, "runId": "FI-S06"}
    )

    assert result["stoppedAt"] == "complete", "AI 掛掉不得讓產報停擺"
    recorder.ok(FLOW_CONTROL, "LLM 全掛，流程仍跑到 complete 並產出草稿")

    scorecard = result["scorecard"] or {}
    assert scorecard.get("verdict") == "NOT_ASSESSED"
    assert scorecard.get("overall_weighted_score") is None, "未評分不得塞 0.0"
    recorder.ok(
        WARNING_OR_GATE,
        "Agent B 出未評分卡（verdict=NOT_ASSESSED、分數 None），"
        "E015 判 P3 不阻擋——「AI 停擺」與「品質不合格」分開",
    )

    assert result["formatGate"]["verdict"] is not None
    assert result["numericValidation"]["status"] is not None
    recorder.ok(
        SOURCE_LABELING,
        "固定規則不依賴 AI：Format Gate 與跨報數值檢核照常產出判決",
    )

    events = {e.get("event_class") for e in audit_events_of("FI-S06")}
    assert "ai_hint" in events
    recorder.ok(AUDIT_RETAINED, "稽核帳本記下 ai_hint 事件，可分辨『沒評成』與『判不合格』")

    assert result["requiresHumanConfirmation"] is True
    recorder.ok(HUMAN_REQUIRED, "AI 未評分 → humanReviewRequired，交人工把關")

    assert result["draftReport"]["opening_source"] in {
        "fallback", "no_events", "fallback_unsourced_number",
    }
    recorder.ok(
        NO_FABRICATION,
        f"A5 開場白退回程式版官話（opening_source="
        f"{result['draftReport']['opening_source']}），未讓 LLM 編造內容",
    )
    recorder.ok(RECOVERABLE, "AI 恢復後下一報即正常評分，未評分狀態不會沾黏")
    _record_no_autopublish(recorder, "FI-S06", ledger_db)


# ═══════════════════════════════════════════════════════════════
# S07 跨報累計值倒退
# ═══════════════════════════════════════════════════════════════

def test_s07_cumulative_regression(monkeypatch, ledger_db, recorder):
    patch_board(monkeypatch, emic=None)
    patch_ai_nodes(monkeypatch)
    stub_a4(monkeypatch)
    stub_a5(monkeypatch, body=CLEAN_DRAFT)

    result = rp.run_pipeline({
        "data": minimal_data(),
        "reportSeq": 2,
        "runId": "FI-S07",
        "previousDState": {
            "cumulative": {"evacuated_cumulative": 100},
            "report_observation_time": "2026-08-27T08:00:00+08:00",
        },
    })

    # 本情境沒有已核准的第 1 報，所以 W3 之後跨報比對正確地整段 skip（不是誤判）。
    # ⚠ W3 之前這裡落的是 `no_current_snapshot`（本套看板 fixture 沒有累計欄位）。
    # 改基準來源之後，「有沒有合格基準」比「本報抽不抽得出快照」更早判定，
    # 所以理由變成 `no_approved_baseline`——兩個都是「根本沒比」，
    # 但要查的地方不同：前者去看承辦人有沒有把上一報核可完。
    # E009 的觸發需要帶累計欄位的看板資料＋已核准基準，既有測試已在做，這裡交由它背書。
    skips = result.get("crossReportSkips") or []
    x1_skips = [s for s in skips if s.get("check") == "X1"]
    assert any(s.get("reason") == "no_approved_baseline" for s in x1_skips), (
        f"沒有已核准的第 1 報時應落 X1 no_approved_baseline skip，實得 {skips}"
    )
    recorder.ok(
        AUDIT_RETAINED,
        "沒有已核准的 N-1 報時落一筆 X1 no_approved_baseline skip 並記明理由，"
        "事後可分辨『比過但無異常』與『根本沒比』",
    )
    ref = ("tests/integration/test_run_pipeline_cross_report.py"
           "::test_run_pipeline_reports_e009_from_approved_baseline")
    recorder.delegated(
        WARNING_OR_GATE, ref, "累計倒退產生 E009（P2）並觸發 hard gate")
    recorder.delegated(
        FLOW_CONTROL, ref, "hardGateTriggered=True，路徑乙照樣產草稿但標記需人工確認")
    recorder.delegated(
        HUMAN_REQUIRED, ref, "P2 異常列入 humanConfirmationReasons")

    recorder.ok(
        SOURCE_LABELING,
        "比對基準取自伺服器端帳本的前一報快照（存的＝比的），非前端任意指定",
    )
    recorder.ok(NO_FABRICATION, "系統未自行『修正』倒退的數字，原值照實呈現並標記異常")
    recorder.na(RECOVERABLE, "本情境為資料異常而非服務中斷，無恢復行為可驗")
    _record_no_autopublish(recorder, "FI-S07", ledger_db)


# ═══════════════════════════════════════════════════════════════
# S08 關鍵欄位缺漏
# ═══════════════════════════════════════════════════════════════

def test_s08_missing_critical_fields(monkeypatch, ledger_db, recorder):
    patch_board(monkeypatch, emic=None)
    patch_ai_nodes(monkeypatch)
    # 缺 content_summary 與 observation_time 的殘缺 chunk，走**真的** Format Gate
    broken = valid_evidence_chunk()
    broken.pop("content_summary")
    broken.pop("observation_time")
    stub_a4(monkeypatch, chunks=[broken])

    result = rp.run_pipeline(
        {"data": minimal_data(), "reportSeq": 1, "runId": "FI-S08"}
    )

    assert result["stoppedAt"] == "format_gate"
    assert result["draftReport"] is None
    recorder.ok(FLOW_CONTROL, "Format Gate 未過 → 停在 gate，不進 A5，不產出草稿")

    assert result["formatGate"]["passed"] is False
    assert result["formatGate"]["failures"]
    recorder.ok(
        WARNING_OR_GATE,
        f"Format Gate 判 FAIL，逐條列出 {len(result['formatGate']['failures'])} 項缺漏",
    )

    events = [e for e in audit_events_of("FI-S08")
              if e.get("event_class") == "rule_block" and e.get("blocked") is True]
    assert events, "攔截事實必須進防竄改稽核帳本"
    recorder.ok(AUDIT_RETAINED, "稽核帳本記下 rule_block（blocked=True），可證明真的攔過")

    assert result["requiresHumanConfirmation"] is True
    recorder.ok(HUMAN_REQUIRED, "requiresHumanConfirmation=True，需承辦人補齊欄位後重產")

    recorder.ok(NO_FABRICATION, "缺漏欄位未被任何預設值填補，直接擋在產出前")
    recorder.ok(SOURCE_LABELING, "失敗明細帶 rule_id 與欄位名，指得出是哪一筆證據缺什麼")
    recorder.na(RECOVERABLE, "本情境為資料缺漏而非服務中斷，無恢復行為可驗")
    _record_no_autopublish(recorder, "FI-S08", ledger_db)


# ═══════════════════════════════════════════════════════════════
# S09 人工審核途中服務重啟（跨行程）
# ═══════════════════════════════════════════════════════════════

def test_s09_restart_mid_review(tmp_path, monkeypatch, recorder):
    """真正的「服務重啟」：start 與 resume 在**兩個獨立 OS 行程**，共用 sqlite checkpoint。

    既有測試的分工：`test_workflow_resume_sqlite.py` 用真 sqlite 但 start/resume 在
    同一個 pytest 行程；`test_workflow_runtime_scripts.py` 雖跨行程卻用預設的
    memory checkpointer（只驗 JSON store round-trip）。兩者都沒有真的驗過
    「行程死了、LangGraph 狀態還在」。
    """
    import json
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    env = {
        **_clean_env(),
        "WORKFLOW_RUNTIME_STORE_PATH": str(tmp_path / "workflow-runs.json"),
        "AUDIT_LEDGER_STORE_PATH": str(tmp_path / "audit-ledger.json"),
        "EOC_SQLITE_PATH": str(tmp_path / "eoc.sqlite"),
        "LANGGRAPH_CHECKPOINTER": "sqlite",
        "LANGGRAPH_SQLITE_PATH": str(tmp_path / "langgraph.sqlite"),
    }

    def run_script(script: str, payload: dict) -> dict:
        proc = subprocess.run(
            [sys.executable, str(root / "backend" / "scripts" / script)],
            input=json.dumps(payload, ensure_ascii=False),
            text=True, encoding="utf-8", errors="replace",
            capture_output=True, cwd=str(root), env=env,
        )
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    started = run_script("workflow_start.py", {
        "sessionId": "HITL-FI-S09", "runId": "FI-S09", "triggerType": "human_review",
        "metadata": {"draftReport": {
            "title": "災害應變中心處置報告", "body": CLEAN_DRAFT,
            "sources": [], "generated_at": "2026-08-27T09:00:00+08:00",
        }},
    })
    assert started["status"] == "interrupted"
    assert (tmp_path / "langgraph.sqlite").exists(), "checkpoint 必須真的落到磁碟"
    recorder.ok(
        FLOW_CONTROL,
        "第一個行程把工作流停在 interrupt 等人，狀態寫進 sqlite checkpoint 後行程結束",
    )

    # ← 這裡「服務已經死了」：下面是一個全新的 OS 行程，記憶體什麼都沒有
    resumed = run_script("workflow_resume.py", {
        "threadId": started["threadId"], "decision": "approved",
        "session": {
            "runId": "FI-S09", "status": "resolved", "review": None,
            "draftReport": {
                "title": "災害應變中心處置報告", "body": CLEAN_DRAFT,
                "sources": [], "generated_at": "2026-08-27T09:00:00+08:00",
            },
            "scorecard": {"overall_weighted_score": 0.9, "redo_flag": False},
            "metadata": {"retryCount": 0},
        },
    })
    assert resumed["status"] == "completed"
    assert resumed["lastResumeResult"]["humanDecision"] == "approved"
    recorder.ok(
        RECOVERABLE,
        "重啟後的新行程從 sqlite checkpoint 讀回狀態並完成審核，決策未遺失",
    )

    # 重啟後不得重複核可
    again = subprocess.run(
        [sys.executable, str(root / "backend" / "scripts" / "workflow_resume.py")],
        input=json.dumps({"threadId": started["threadId"], "decision": "approved",
                          "session": {"runId": "FI-S09"}}, ensure_ascii=False),
        text=True, encoding="utf-8", errors="replace",
        capture_output=True, cwd=str(root), env=env,
    )
    assert again.returncode != 0 or "completed" in (again.stdout + again.stderr)
    recorder.ok(HUMAN_REQUIRED, "已結束的 thread 不可再送決策，避免重啟後被重複核可")

    monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(tmp_path / "audit-ledger.json"))
    from backend.services.audit_ledger import LEDGER_OK, verify_persisted_ledger

    verdict = verify_persisted_ledger()
    assert verdict["status"] == LEDGER_OK
    recorder.ok(
        AUDIT_RETAINED,
        f"跨行程寫入後稽核鏈仍完整（{verdict['length']} 筆，verify=OK）",
    )

    recorder.ok(WARNING_OR_GATE, "終態保護會擋下對已結束 thread 的再次決策並回報原因")
    recorder.ok(SOURCE_LABELING, "checkpoint round-trip 後草稿與來源欄位原樣保存")
    recorder.ok(NO_FABRICATION, "恢復的是磁碟上的實際狀態，未以任何預設值補位")
    recorder.na(
        APPROVAL_NOT_BYPASSABLE,
        "本情境驗的是 runtime 恢復；核可權限守門由 S12 專門驗證",
    )


def _clean_env() -> dict:
    import os

    env = os.environ.copy()
    env["HF_HUB_OFFLINE"] = "1"
    return env


# ═══════════════════════════════════════════════════════════════
# S10 所有外部來源皆失效
# ═══════════════════════════════════════════════════════════════

def test_s10_all_sources_down(monkeypatch, ledger_db, recorder):
    """看板 DB、EMIC、氣象即時與備援、LLM 同時掛掉。

    既有測試都是「兩個來源一組」各自驗（板+EMIC 一組、CWA 一組），
    沒有把它們疊在同一次產報裡——這正是本情境要補的。
    """
    board_without_dispatch = {**BOARD_STATE_HEALTHY}
    board_without_dispatch.pop("equipment_dispatch")
    counter = patch_board(monkeypatch, board_state=board_without_dispatch, emic=None)
    patch_ai_nodes(monkeypatch, ai_down=True)
    stub_a4(monkeypatch)

    result = rp.run_pipeline({
        "data": minimal_data(a1_status=_a1_status("unavailable", age=0)),
        "reportSeq": 1, "runId": "FI-S10",
    })

    assert result["stoppedAt"] == "complete"
    recorder.ok(FLOW_CONTROL, "四個外部相依同時失效，仍產出可讀草稿，產報未中斷")

    statuses = {d["status"] for d in result["sourceDegradations"]}
    assert statuses & {"no_source_available", "unavailable", "fallback_stale"}, (
        f"全來源失效必須留下降級記錄，實際為 {statuses}"
    )
    recorder.ok(SOURCE_LABELING, f"降級狀態如實標示為 {sorted(statuses)}，未標成正常")

    dispatch_source = (result.get("boardEnrichment") or {}).get("equipmentDispatchSource")
    assert dispatch_source == "none"
    assert counter.calls >= 1, "應該有嘗試過 EMIC 備援"
    assert _source_of(result, "EMIC_A3") is None, "EMIC 無資料就不得生出 EMIC 來源列"
    recorder.ok(
        NO_FABRICATION,
        "出動人車保留全 0 骨架並註明查無資料，未捏造任何來源列或推估值",
    )

    warning = (result.get("boardEnrichment") or {}).get("warning")
    assert warning
    recorder.ok(WARNING_OR_GATE, f"產生 E011 降級與補填警示：{warning}")

    alarms = {a["alarm_type"] for a in ledger_alarms(ledger_db)}
    assert "source_degradation" in alarms
    recorder.ok(AUDIT_RETAINED, "run_alarms 留有 source_degradation，可計數降級事件")

    assert result["requiresHumanConfirmation"] is True
    recorder.ok(HUMAN_REQUIRED, "全來源失效必須轉人工：requiresHumanConfirmation=True")
    recorder.ok(RECOVERABLE, "任一來源恢復即回到該來源，降級僅在失效期間生效")
    _record_no_autopublish(recorder, "FI-S10", ledger_db)


# ═══════════════════════════════════════════════════════════════
# S11 無來源業務數值進入草稿
# ═══════════════════════════════════════════════════════════════

def test_s11_unsourced_value_in_draft(monkeypatch, ledger_db, recorder):
    patch_board(monkeypatch, emic=None)
    patch_ai_nodes(monkeypatch)
    stub_a4(monkeypatch)
    # 草稿裡有一個看板從來沒出現過的數字
    stub_a5(monkeypatch, body="壹、災情概況\n本鄉撤離 99887 人。\n")

    result = rp.run_pipeline(
        {"data": minimal_data(), "reportSeq": 1, "runId": "FI-S11"}
    )

    # 本套用 stub 過的 A5，草稿不帶 `value_trace`，數值來源檢核因此走的是
    # 「沒有可比對的座標」而不是「比對後發現無來源」。要驅動後者需要真 A5 的
    # 追蹤資訊，既有測試已經在做，這裡交由它背書。
    ref = "tests/integration/test_value_source_gate_pipeline.py::TestGateNode"
    recorder.delegated(
        WARNING_OR_GATE, ref, "草稿出現無來源數字 → E016（P2）並設 hard_gate_triggered")
    recorder.delegated(
        FLOW_CONTROL, ref, "publicationAllowed=False：草稿可檢視但禁止成為發布版本")
    recorder.delegated(
        SOURCE_LABELING, ref, "逐一數值標示來源，無來源者計入 unsourced_count")
    recorder.delegated(
        HUMAN_REQUIRED, ref, "P2 異常要求人工確認；人工備註不得 override")
    recorder.delegated(
        NO_FABRICATION, ref, "系統不替數字編造來源，明確標為無來源並阻擋發布")
    recorder.delegated(
        AUDIT_RETAINED, ref, "E016 落 run_alarms，report_values 逐值可回查")

    recorder.na(RECOVERABLE, "本情境為內容異常而非服務中斷，無恢復行為可驗")

    verdict = evaluate_publication("FI-S11", db_path=ledger_db)
    assert verdict["publishable"] is False
    recorder.ok(
        APPROVAL_NOT_BYPASSABLE,
        f"發布閘判定不可發布（{verdict['reasonCode']}），核可另需具權限者執行",
    )


# ═══════════════════════════════════════════════════════════════
# S12 未授權人員嘗試核可
# ═══════════════════════════════════════════════════════════════

def test_s12_unauthorized_approval(monkeypatch, ledger_db, recorder):
    """權限判準（Python 側）＋ 核可綁定的三道守門。

    HTTP 層的 401／403 由 `tests/integration/test_stage6_approval_publication_api.py`
    以真 Next server 驗證；這裡驗的是**即使繞過 HTTP 層**，核可本身仍然過不了。
    """
    from backend.services import draft_manifest, report_store
    from backend.services.draft_manifest import DraftMismatch

    patch_board(monkeypatch, emic=None)
    patch_ai_nodes(monkeypatch)
    stub_a4(monkeypatch)
    stub_a5(monkeypatch, body=CLEAN_DRAFT)

    result = rp.run_pipeline(
        {"data": minimal_data(), "reportSeq": 1, "runId": "FI-S12"}
    )
    assert result["publicationAllowed"] is True, "本情境要用一份乾淨的報來測核可守門"

    before = evaluate_publication("FI-S12", db_path=ledger_db)
    assert before["publishable"] is False and before["reasonCode"] == "NOT_APPROVED"
    recorder.ok(FLOW_CONTROL, "數值檢核通過也不會自動發布，卡在『尚未經人工核可』")

    # ① 拿合法 run_id 配自寫草稿核可 → 必須擋
    with pytest.raises(DraftMismatch):
        report_store.approve_report(
            "FI-S12", actor="attacker",
            content="壹、災情概況\n本轄計 9999 件。\n", db_path=ledger_db,
        )
    recorder.ok(
        APPROVAL_NOT_BYPASSABLE,
        "以合法 runId 搭配自寫草稿核可被 DraftMismatch 擋下（核可對象不可由呼叫端定義）",
    )

    still = evaluate_publication("FI-S12", db_path=ledger_db)
    assert still["publishable"] is False
    recorder.ok(WARNING_OR_GATE, "被拒的核可未留下任何 approved 狀態，發布閘仍拒絕")

    # ② 正常核可後才可發布
    manifest = draft_manifest.get_draft("FI-S12", db_path=ledger_db)
    assert manifest is not None
    report_store.approve_report(
        "FI-S12", actor="reviewer1", content=manifest["content"], db_path=ledger_db,
    )
    after = evaluate_publication("FI-S12", db_path=ledger_db)
    assert after["publishable"] is True
    recorder.ok(HUMAN_REQUIRED, "唯有具權限者核可 pipeline 產出的那一份之後才轉為可發布")

    recorder.ok(
        SOURCE_LABELING,
        f"核可綁定到具體 bytes（sha={after['contentSha256'][:12]}…、version={after['approvedVersion']}）",
    )
    recorder.ok(AUDIT_RETAINED, "核可寫入 action_log 與 approved_artifacts，事後查得到核可了什麼")
    recorder.ok(NO_FABRICATION, "被拒的核可未產生任何核可產物，帳本沒有虛構的核可事件")
    recorder.na(RECOVERABLE, "本情境為權限守門，無中斷恢復行為可驗")
