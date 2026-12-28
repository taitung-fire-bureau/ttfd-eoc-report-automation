"""數值來源檢核的正式接線測試（階段 5 / DEVLOG-061）。

    python -m pytest tests/integration/test_value_source_gate_pipeline.py -q

本檔專門鎖**呼叫端**，不只鎖純函式。階段 3 的教訓是「抽出 helper 讓它可測，只完成了
一半」——呼叫端沒測的話，把整行呼叫刪掉測試仍然全綠。這裡同時涵蓋：

  路徑乙 `backend/scripts/run_pipeline.py`   ← 承辦人實際在用的那一條
  完整圖 `backend/graph/workflow.py build_graph()`   ← 目前只有測試會編譯它，
      **不是**「路徑甲」——路徑甲另指 `workflow_runtime.py`（A6 審核那條，
      見 `docs/technical/fixed_rules_vs_ai_hints.md` §6.1），兩者是不同的圖
  A5 開場白後檢核（差距表 C25）
  DOCX 旁掛 + 帳本回查（要求 ⑧）
"""

import inspect
import json
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

from backend.agents.value_source_gate import value_source_gate
from backend.services import value_provenance as vp

_OFFLINE_ENV = {"LLM_PROVIDER": "ollama", "AGENT_B_LLM_PROVIDER": "ollama"}


def _state_with_draft(body, trace=None, **extra):
    state = {"run_id": "RUN-VP-1", "draft_report": {"body": body},
             "value_trace": trace or [], "active_errors": []}
    state.update(extra)
    return state


def _trace(value, **kw):
    base = {"trace_id": "TV-0001", "value": value, "rendered": str(value),
            "chapter": "陸、災情統計", "table_id": "casualty_rows", "column": "死亡（人）",
            "row_label": "臺東市", "field": None, "source": None,
            "derived": False, "derivation": None}
    base.update(kw)
    return base


# ═══════════════════════════════════════════════════════════════
# 1. 節點本身
# ═══════════════════════════════════════════════════════════════

class TestGateNode:
    def test_clean_draft_does_not_trigger_hard_gate(self):
        out = value_source_gate(_state_with_draft("| 臺東市 | 3 |", [_trace(3)]))
        assert "active_errors" not in out
        assert out["hard_gate_triggered"] is False
        assert out["value_provenance_summary"]["status"] == "ok"

    def test_unsourced_value_triggers_hard_gate(self):
        out = value_source_gate(_state_with_draft("撤離 99887 人"))
        assert [e["code"] for e in out["active_errors"]] == ["E016"]
        assert out["hard_gate_triggered"] is True

    def test_node_returns_only_new_errors(self):
        """reducer 是 operator.add——回全量會讓上游錯誤被重複累加。"""
        prior = [{"code": "E009", "severity": "P2", "resolved": False}]
        out = value_source_gate(_state_with_draft("撤離 99887 人", active_errors=prior))
        assert [e["code"] for e in out["active_errors"]] == ["E016"]

    def test_existing_p2_keeps_hard_gate_on_even_when_values_are_clean(self):
        prior = [{"code": "E009", "severity": "P2", "resolved": False}]
        out = value_source_gate(
            _state_with_draft("| 臺東市 | 3 |", [_trace(3)], active_errors=prior))
        assert out["hard_gate_triggered"] is True

    def test_incomplete_manual_entry_surfaces_as_unsourced(self):
        """要求 ⑤ 的端到端版本：少了 actor，這個 120 就必須現形。"""
        entry = {"field": "evacuated_cumulative", "value": 120, "source": "電話通報",
                 "reason": "看板未更新", "recorded_at": "2026-08-29T10:00:00+08:00"}
        out = value_source_gate(
            _state_with_draft("累計撤離 120 人", manual_value_entries=[entry]))
        assert out["value_provenance_summary"]["unsourced_count"] == 1
        assert [e["code"] for e in out["active_errors"]] == ["E016"]

    def test_complete_manual_entry_cannot_override_report_validation(self):
        entry = {"field": "evacuated_cumulative", "value": 120, "source": "電話通報",
                 "reason": "看板未更新", "actor": "值班承辦",
                 "recorded_at": "2026-08-29T10:00:00+08:00"}
        out = value_source_gate(
            _state_with_draft("累計撤離 120 人", manual_value_entries=[entry]))
        assert out["value_provenance_summary"]["unsourced_count"] == 1
        assert out["value_provenance"][0]["status"] == vp.STATUS_UNSOURCED


# ═══════════════════════════════════════════════════════════════
# 2. 呼叫端接線（刪掉呼叫這一行，以下必須變紅）
# ═══════════════════════════════════════════════════════════════

class TestWiring:
    def _run_pipeline_source(self):
        """產報流程的原始碼。

        ⚠ 讀的是 `_run_pipeline`（實作）而不是 `run_pipeline`——後者自階段 8 起只是
        一層「炸了也要留下量測」的薄外殼，讀它會什麼接線都看不到。兩個都串起來，
        將來若又把實作搬回外層也不會漏。
        """
        from backend.scripts import run_pipeline

        return (
            inspect.getsource(run_pipeline.run_pipeline)
            + inspect.getsource(run_pipeline._run_pipeline)
        )

    def test_run_pipeline_actually_calls_the_gate(self):
        assert "value_source_gate(state)" in self._run_pipeline_source()

    def test_gate_runs_after_a5_and_before_agent_b(self):
        src = self._run_pipeline_source()
        # 比對「呼叫 A5 的那一行」而不是寫死的整串 `a5_drafting_specialist(state)`：
        # commit bb04046 把它改成 `a5_drafting_specialist({**state, "organize_actions": True})`，
        # 順序完全沒變，這個測試卻紅了——接線測試要守的是**順序**，
        # 不是參數怎麼包（同「`inspect.getsource` 型接線測試會被重構打破」那條踩雷）。
        assert src.index("a5_out = a5_drafting_specialist(") \
            < src.index("value_source_gate(state)") \
            < src.index("agent_b_scorer(state)")

    def test_run_pipeline_surfaces_and_ledgers_the_result(self):
        src = self._run_pipeline_source()
        assert 'result["valueProvenance"]' in src
        # W4：`_record_values_if_enabled` 是掛在 `EOC_RUN_LEDGER` 後面的鏡像寫入，
        # 與 `validate_numeric_report()` 寫的是同一份清單、同一張表、同一個 run_id。
        # 鏡像已移除，這裡改成守住**真正的**寫入端接線：value_provenance 必須被送進去。
        assert "_record_values_if_enabled" not in src
        assert 'provenance_records=state.get("value_provenance") or []' in src
        assert '_record_check_alarms_if_enabled(run_id, "數值來源檢核", state)' in src

    def test_run_pipeline_accepts_manual_value_entries_from_payload(self):
        assert 'manual_value_entries=payload.get("manualValueEntries")' \
            in self._run_pipeline_source()

    def test_graph_wires_the_node_between_a5_and_agent_b(self):
        """完整圖（`build_graph()`）的節點順序：A5 → value_source_gate → Agent B。

        ⚠ 這裡的「完整圖」不是「路徑甲」——路徑甲另指 `workflow_runtime.py`
        （A6 審核那條，見 `docs/technical/fixed_rules_vs_ai_hints.md` §6.1）。
        本測試只驗證「節點順序」，**不代表 E016 在這張完整圖會真的擋人**——
        見下面 `test_route_after_agent_b_does_not_consume_hard_gate_flag`。
        這張完整圖目前沒有任何前端動作會執行到（只有 pytest 在跑）；正式產報
        擋不合格報告是路徑乙 `publicationAllowed` 與 `review.js` 的守門。
        真正把 hard_gate 接上是「路徑合流」階段的工作，見
        `docs/technical/fixed_rules_vs_ai_hints.md`。
        """
        from backend.graph import workflow
        src = inspect.getsource(workflow.build_graph)
        assert 'builder.add_node("value_source_gate", value_source_gate)' in src
        assert 'builder.add_edge("a5_drafting_specialist", "value_source_gate")' in src
        assert 'builder.add_edge("value_source_gate", "agent_b_scorer")' in src
        assert 'builder.add_edge("a5_drafting_specialist", "agent_b_scorer")' not in src

    def test_route_after_agent_b_does_not_consume_hard_gate_flag(self):
        """記錄已知限制（階段 5 驗收，2026-08-30）：`value_source_gate` 在完整圖
        （`build_graph()`，非路徑甲）會設 `hard_gate_triggered=True`，但
        `route_after_agent_b` 兩條邊都是無條件邊，從不讀這個旗標——E016 在這張
        完整圖裡**不會**讓流程停下來等人。

        這不是本測試在「認證」這個行為是對的；是刻意留一個會失敗的訊號：
        等「路徑合流」把 hard_gate 接上之後，這個測試理應失敗，屆時應該把本測試
        改寫成正向驗證（E016 真的會走進 hard_gate），而不是繼續斷言「不讀」。
        """
        from backend.graph import workflow
        src = inspect.getsource(workflow.route_after_agent_b)
        assert "hard_gate_triggered" not in src, (
            "route_after_agent_b 現在會讀 hard_gate_triggered 了——"
            "代表完整圖的 E016 阻擋已經接上，請把本測試改寫成正向驗證，"
            "並更新 fixed_rules_vs_ai_hints.md 的已知限制段落。"
        )

    def test_a5_uses_the_tracing_composer_and_checks_the_narrative(self):
        from backend.agents import a5_drafting_specialist as a5
        src = inspect.getsource(a5.a5_drafting_specialist)
        assert "compose_markdown_with_values(" in src
        assert "check_narrative_numbers(" in src
        assert '"value_trace": value_trace' in src

    def test_alarm_extractor_handles_value_provenance(self):
        from backend.services import report_store
        alarms = report_store._extract_alarms("數值來源檢核", {
            "value_provenance_summary": {"status": "unsourced_values",
                                         "unsourced_count": 2, "total": 10,
                                         "digest": "d", "unsourced": []}})
        assert [a["alarm_type"] for a in alarms] == ["unsourced_value"]
        assert alarms[0]["code"] == "E016" and alarms[0]["severity"] == "P2"

    def test_not_checked_is_ledgered_separately_from_unsourced(self):
        """「查出問題」與「根本沒查」在稽核上必須分得開。"""
        from backend.services import report_store
        alarms = report_store._extract_alarms("數值來源檢核", {
            "value_provenance_summary": {"status": "not_checked", "note": "boom"}})
        assert [a["alarm_type"] for a in alarms] == ["value_provenance_not_checked"]


# ═══════════════════════════════════════════════════════════════
# 3. A5 開場白後檢核（差距表 C25）
# ═══════════════════════════════════════════════════════════════

@pytest.mark.skipif(not Path("tests/fixtures/board_replay").exists(),
                    reason="需要 board_replay fixtures")
class TestNarrativePostCheck:
    def _state(self):
        import glob
        path = sorted(glob.glob("tests/fixtures/board_replay/*/seq_*.json"))[0]
        state = json.load(open(path, encoding="utf-8"))
        state["run_id"] = "RUN-VP-N"
        return state

    def test_llm_that_invents_a_number_is_rolled_back(self):
        from backend.agents import a5_drafting_specialist as a5
        state = self._state()
        with patch.dict(os.environ, _OFFLINE_ENV), \
             patch.object(a5, "_generate_narrative",
                          return_value=("本縣已預防性撤離 987654 人。", "llm")):
            out = a5.a5_drafting_specialist(state)
        assert out["draft_report"]["opening_source"] == "fallback_unsourced_number"
        assert "987654" not in out["draft_report"]["body"], "捏造的數字不得留在草稿裡"
        assert [e["code"] for e in out["active_errors"]] == ["E017"]
        assert all(e["severity"] == "P3" for e in out["active_errors"]), "E017 不得阻擋"

    def test_llm_quoting_same_number_without_semantic_location_is_rejected(self):
        from backend.agents import a5_drafting_specialist as a5
        state = self._state()
        # 用報告裡真實存在的數字造一句開場白
        from backend.services.report_composer import compose_markdown_with_values
        _, trace = compose_markdown_with_values(state)
        real = next(str(int(r["value"])) for r in trace if r["value"] > 1)
        with patch.dict(os.environ, _OFFLINE_ENV), \
             patch.object(a5, "_generate_narrative",
                          return_value=(f"本縣統計 {real} 件。", "llm")):
            out = a5.a5_drafting_specialist(state)
        assert out["draft_report"]["opening_source"] == "fallback_unsourced_number"
        assert "E017" in [e["code"] for e in out.get("active_errors", [])]

    def test_a5_emits_value_trace_for_the_gate(self):
        from backend.agents import a5_drafting_specialist as a5
        with patch.dict(os.environ, _OFFLINE_ENV), \
             patch.object(a5, "_generate_narrative", return_value=(None, "fallback")):
            out = a5.a5_drafting_specialist(self._state())
        assert out["value_trace"], "A5 必須把數值追溯交給下游，否則整條檢核形同虛設"
        summary = value_source_gate({**self._state(), **out})["value_provenance_summary"]
        assert summary["status"] == "unsourced_values"
        assert summary["unsourced_count"] > 0, "舊 fixture 沒有 DB row id，不得假裝已驗證"


# ═══════════════════════════════════════════════════════════════
# 4. DOCX 旁掛 + 帳本回查（要求 ⑧）
# ═══════════════════════════════════════════════════════════════

class TestExportAndAudit:
    def test_docx_sidecar_lets_you_trace_any_number_back(self):
        from backend.services.report_renderer import render_markdown_to_docx
        records = value_source_gate(_state_with_draft(
            "## 陸、災情統計\n\n| 臺東市 | 3 |",
            [_trace(3, source={"source_system": "TTFD_BOARD_DB",
                               "source_mode": "primary",
                               "source_record_id": "casualty#2026"})],
        ))["value_provenance"]
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "r.docx")
            render_markdown_to_docx("## 陸、災情統計\n\n| 鄉鎮市別 | 死亡（人）|\n|---|---|\n| 臺東市 | 3 |",
                                    out, value_provenance=records)
            sidecar = json.loads(Path(f"{out}.values.json").read_text(encoding="utf-8"))
        assert sidecar, "旁掛檔不得為空"
        entry = next(e for e in sidecar if e["rendered"] == "3")
        assert entry["provenance_id"].startswith("VP-")
        assert entry["source_system"] == "TTFD_BOARD_DB"
        assert entry["table_id"] == "casualty_rows"
        assert entry["column"] == "死亡（人）"

    def test_docx_properties_carry_the_digest(self):
        from docx import Document
        from backend.services.report_renderer import render_markdown_to_docx
        records = value_source_gate(_state_with_draft("| 臺東市 | 3 |", [_trace(3)]))["value_provenance"]
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "r.docx")
            render_markdown_to_docx("內文", out, workflow_run_id="RUN-VP-1",
                                    value_provenance=records)
            props = json.loads(Document(out).core_properties.comments)
        assert props["value_count"] == len(records)
        assert props["unsourced_value_count"] == 0
        # digest 可能被縮短以符合 python-docx 的 255 字元硬限制；完整值在旁掛 JSON 與帳本裡。
        assert vp.compute_digest(records).startswith(props["value_provenance_digest"])
        assert props["value_provenance_digest"]

    def test_properties_blob_never_exceeds_the_255_char_limit(self):
        """python-docx 的 core property 上限是硬限制，超過會讓**整份 DOCX 產不出來**。

        階段 5 加三個欄位時實測就爆掉（262 字元）——這條測試是為了不再爆第二次。
        """
        from backend.services.report_renderer import _build_properties_blob
        long_run_id = "RUN-" + "X" * 80
        blob = _build_properties_blob(long_run_id, "a" * 64, 12, "b" * 64, 3000, 7)
        assert len(blob) <= 255
        assert json.loads(blob)["workflow_run_id"] == long_run_id

    def test_ledger_round_trip_by_provenance_id(self):
        from backend.services import report_store
        records = value_source_gate(_state_with_draft(
            "## 陸、災情統計\n\n| 臺東市 | 3 | 99887 |",
            [_trace(3, source={"source_system": "TTFD_BOARD_DB", "source_mode": "primary"})],
        ))["value_provenance"]
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "eoc_test.sqlite"
            assert report_store.record_values("RUN-VP-1", records, db_path=db) == len(records)
            # 重跑同一報不得留下兩份
            report_store.record_values("RUN-VP-1", records, db_path=db)
            assert len(report_store.get_values("RUN-VP-1", db_path=db)) == len(records)

            unsourced = report_store.get_values("RUN-VP-1", status="unsourced", db_path=db)
            assert [r["rendered"] for r in unsourced] == ["99887"]

            pid = next(r["provenance_id"] for r in records if r["rendered"] == "3")
            row = report_store.get_values("RUN-VP-1", provenance_id=pid, db_path=db)[0]
            assert row["source_system"] == "TTFD_BOARD_DB"
            assert row["table_id"] == "casualty_rows"
            assert row["column_name"] == "死亡（人）"
            assert row["row_label"] == "臺東市"

    def test_manual_entry_does_not_become_source_override(self):
        """人工備註不可把未連到來源 row/field 的數值標成正確。"""
        from backend.services import report_store
        entry = {"field": "evacuated_cumulative", "value": 120,
                 "source": "民政處電話通報", "reason": "看板尚未更新",
                 "actor": "值班承辦 王小明", "recorded_at": "2026-08-29T10:00:00+08:00"}
        records = value_source_gate(
            _state_with_draft("累計撤離 120 人", manual_value_entries=[entry]))["value_provenance"]
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "eoc_test.sqlite"
            report_store.record_values("RUN-VP-M", records, db_path=db)
            row = report_store.get_values("RUN-VP-M", db_path=db)[0]
        assert row["status"] == "unsourced"
        assert row["source_ref"] is None
