"""run_pipeline（dashboard 正式產報路徑）的跨報比對 wiring 測試 — DEVLOG-056。

驗證 payload.previousDState 帶累計快照時，run_pipeline 內的 A3 能吃到
看板 enrich 塞進 state 的 evacuation_rows 並產出 E009／設 hardGateTriggered。
A4／Format Gate 以 stub 取代（不碰嵌入模型與 Ollama），Format Gate 判 FAIL
讓流程停在 gate——本測試只驗 A3 之前的跨報 wiring。
"""
from __future__ import annotations

import backend.scripts.run_pipeline as rp


def _make_previous_d_state(cumulative=None):
    prev = {
        "rainfall": {},
        "wind_speed": {},
        "power_outage": 0,
        "evacuation": 0,
        "traffic_blocks": [],
        "timestamp": "2026-03-17T06:00:00+08:00",
    }
    if cumulative is not None:
        prev["cumulative"] = cumulative
    return prev


def _minimal_data():
    """一個雨量站 → 至少一筆 raw_evidence（避免 E001 空證據路徑）。"""
    return {"rainfall": [{"name": "臺東", "town": "臺東市", "hr1": "5"}]}


def _stub_heavy_stages(monkeypatch, evacuation_rows):
    """看板 enrich 注入指定 rows；A4／Format Gate 換輕量 stub。"""

    def _fake_enrich(state):
        state["evacuation_rows"] = evacuation_rows
        return {"sourceUsed": "db", "event": "測試颱風", "seq": 6, "warning": None}

    def _fake_a4(state):
        return {
            "d_state_vector": {"rainfall": {}},
            "diff_log": [],
            "evidence_chunks": [],
            "degradation_report": {"fallback_used": False},
        }

    def _fake_gate(state):
        return {
            "format_gate_passed": False,
            "format_gate_failures": ["stub: 測試停在 gate"],
            "format_gate_verdict": "FAIL",
        }

    monkeypatch.setattr(
        "backend.services.pipeline_board_enrich.enrich_state_from_board", _fake_enrich)
    monkeypatch.setattr(
        "backend.agents.a4_context_manager.a4_context_manager", _fake_a4)
    monkeypatch.setattr(
        "backend.agents.format_validation_gate.format_validation_gate", _fake_gate)


def _seed_approved_baseline(event: str, seq: int, cumulative: dict) -> None:
    """在帳本裡放一份**已核准**的第 seq 報，並掛上 W3 的跨報基準。

    走完整核准鏈（草稿進 manifest → 核可時綁內容），因為
    `get_exact_approved_baseline` 的四條件裡有 `approved_content_sha256 IS NOT NULL`
    ——只 `approve_report(run_id)` 建出來的是「核可了 run_id、沒核可內容」，
    那種報本來就不該當基準（W0）。
    """
    from backend.services import draft_manifest, report_store
    from backend.services.numeric_validation import normalize_event_key

    run_id = f"BASE-{seq}"
    body = f"基準第 {seq} 報"
    report_store.upsert_report(
        run_id, event=event, event_key=normalize_event_key(event), report_seq=seq,
        validation_status="passed", publication_blocked=False)
    report_store.record_cross_report_baseline(
        run_id, {"cumulative": cumulative,
                 "report_observation_time": "2026-03-17T06:00:00+08:00"})
    draft_manifest.record_draft(run_id, body, report_seq=seq, event=event)
    report_store.approve_report(run_id, actor="tester", content=body)


def test_run_pipeline_reports_e009_from_approved_baseline(monkeypatch):
    """帳本裡已核准的第 5 報累計 100、本報看板 Σ累計撤離 40
    → activeErrors 含 E009、hardGateTriggered=True。

    W3 之前這裡送的是 `previousDState`（前端值）。改基準來源之後前端值不再算數，
    所以基準改成真的放進帳本——否則這條測試只會證明「沒有基準時不報錯」。
    """
    _stub_heavy_stages(monkeypatch, [{"鄉鎮": "太麻里鄉", "累計撤離": "40"}])
    _seed_approved_baseline("測試颱風", 5, {"evacuated_cumulative": 100})
    payload = {
        "data": _minimal_data(),
        "eventName": "測試颱風",
        "reportSeq": 6,
        # 前端仍會送這個欄位（A4 差異日誌等還在用），但它**不再是基準**：
        # 這裡刻意送一份「上一報 0」的假值，若 X1 又去吃它就抓不到倒退。
        "previousDState": _make_previous_d_state(
            cumulative={"evacuated_cumulative": 0}),
    }
    result = rp.run_pipeline(payload)
    codes = [e["code"] for e in result["activeErrors"]]
    assert "E009" in codes
    assert result["hardGateTriggered"] is True
    # run_pipeline 既有拍板行為：如實回報但不中斷，續跑到 Format Gate（stub FAIL）
    assert result["stoppedAt"] == "format_gate"


def test_run_pipeline_skips_cross_report_without_approved_baseline(monkeypatch):
    """沒有已核准的第 N-1 報 → 不比對、不誤報，理由指向「沒核可」。"""
    _stub_heavy_stages(monkeypatch, [{"鄉鎮": "太麻里鄉", "累計撤離": "40"}])
    payload = {
        "data": _minimal_data(), "eventName": "測試颱風", "reportSeq": 6,
        "previousDState": _make_previous_d_state(
            cumulative={"evacuated_cumulative": 100}),
    }
    result = rp.run_pipeline(payload)
    assert "E009" not in [e["code"] for e in result["activeErrors"]]
    assert {skip["reason"] for skip in result["crossReportSkips"]} == {"no_approved_baseline"}


def test_event_key_is_normalized_before_looking_up_baseline(monkeypatch):
    """事件名帶空格／英文大小寫也要查得到基準。

    帳本的 `event_key` 是正規化過的（`normalize_event_key`），
    而 `event_key_of()` 回的是 state 裡的原字串；少了這一步，
    這類事件名會**安靜地**查不到基準，看起來跟「真的沒核可」一模一樣。
    """
    _stub_heavy_stages(monkeypatch, [{"鄉鎮": "太麻里鄉", "累計撤離": "40"}])
    _seed_approved_baseline("Typhoon  KRATHON 山陀兒", 5, {"evacuated_cumulative": 100})
    payload = {
        "data": _minimal_data(),
        "eventName": "typhoon KRATHON 山陀兒",   # 大小寫與空白都與入帳時不同
        "reportSeq": 6,
    }
    result = rp.run_pipeline(payload)
    assert "E009" in [e["code"] for e in result["activeErrors"]]


def test_run_pipeline_first_report_no_cross_report_errors(monkeypatch):
    """第一報（無 previousDState）→ 無 E009/E010、hardGateTriggered=False"""
    _stub_heavy_stages(monkeypatch, [{"鄉鎮": "太麻里鄉", "累計撤離": "40"}])
    payload = {"data": _minimal_data(), "reportSeq": 1, "previousDState": None}
    result = rp.run_pipeline(payload)
    codes = [e["code"] for e in result["activeErrors"]]
    assert "E009" not in codes
    assert "E010" not in codes
    assert result["hardGateTriggered"] is False
