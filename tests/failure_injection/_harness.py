"""失敗注入測試的共用機具：填答器 ＋ 注入輔助（階段 7）。

## 設計原則

1. **注入只在 I/O 邊界**。所有情境都跑真正的 `run_pipeline()` / `workflow_runtime`，
   只把「外面的世界」換掉（看板載入、EMIC 取數、LLM 呼叫）。
   如果連判斷邏輯都一起 stub，測到的就只是 stub 自己。

2. **不允許留白**。`ScenarioRecorder` 在測試結束時檢查 8 個檢查點是否都有結論；
   不適用要顯式 `na()` 並附理由。「沒驗」與「驗過通過」必須分得出來。

3. **證據要能被人讀**。每個檢查點都要附一句話說明「憑什麼這樣判定」，
   報告直接引用，不需要讀測試原始碼才看得懂。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tests.failure_injection._scenarios import (
    CHECKPOINTS,
    SCENARIOS_BY_ID,
    CheckResult,
)

ARTIFACT_DIR = Path(__file__).resolve().parent / "_artifacts"
RESULTS_PATH = ARTIFACT_DIR / "results.jsonl"


class ScenarioRecorder:
    """一個情境的填答器。測試呼叫 `ok()` / `na()`，結束時自動檢查有沒有漏答。"""

    def __init__(self, scenario_id: str, layer: str = "pytest") -> None:
        if scenario_id not in SCENARIOS_BY_ID:
            raise KeyError(f"未定義的情境：{scenario_id}")
        self.scenario_id = scenario_id
        self.layer = layer
        self._results: dict[str, CheckResult] = {}

    def ok(self, checkpoint: str, evidence: str) -> None:
        """這個檢查點通過，`evidence` 說明憑什麼。"""
        self._record(checkpoint, "pass", evidence)

    def delegated(self, checkpoint: str, test_ref: str, evidence: str) -> None:
        """這個檢查點由**既有測試**證明，不是本套測試現場斷言的。

        為什麼要獨立一種狀態：把它算成 `pass` 會讓報告看起來像這一套測了全部，
        實際上證據在別的檔案。讀報告的人有權知道每一格的證據到底在哪。
        `test_ref` 必填，讓人可以直接去跑那一個測試驗證。
        """
        if not test_ref.strip():
            raise ValueError("delegated 必須指名背書的測試")
        self._record(checkpoint, "delegated", f"{evidence}（證據：{test_ref}）")

    def gap(self, checkpoint: str, evidence: str, backlog_ref: str) -> None:
        """這個檢查點**目前不成立**，是已知缺口。

        為什麼要有這個狀態：測出缺口卻沒有地方記，只剩兩條路——把斷言改鬆
        （報告變成假的），或讓測試一直紅（沒人看得下去）。兩條都不對。
        記成 gap 才能誠實呈現「我們知道這裡還沒做到」，並指到待辦編號。
        `backlog_ref` 必填，讓每個缺口都追得到人。
        """
        if not backlog_ref.strip():
            raise ValueError("gap 必須指名待辦編號")
        self._record(checkpoint, "gap", f"{evidence}（待辦：{backlog_ref}）")

    def na(self, checkpoint: str, reason: str) -> None:
        """這個檢查點在本情境不適用。`reason` 必填——不寫理由就是留白。"""
        if not reason.strip():
            raise ValueError("標記 n/a 必須附理由")
        self._record(checkpoint, "na", reason, reason=reason)

    def _record(self, checkpoint: str, status: str, evidence: str,
                reason: str | None = None) -> None:
        if checkpoint not in CHECKPOINTS:
            raise KeyError(f"未定義的檢查點：{checkpoint}")
        if checkpoint in self._results:
            raise AssertionError(
                f"{self.scenario_id} 的 {checkpoint} 被填了兩次——"
                "一個檢查點只該有一個結論"
            )
        self._results[checkpoint] = CheckResult(checkpoint, status, evidence, reason)

    def finish(self) -> list[dict[str, Any]]:
        """收尾：檢查 8 格都填了，回傳可落檔的紀錄。"""
        missing = [cp for cp in CHECKPOINTS if cp not in self._results]
        if missing:
            raise AssertionError(
                f"{self.scenario_id} 有 {len(missing)} 個檢查點沒有結論：{missing}。"
                "不適用請用 recorder.na(checkpoint, reason) 顯式標記——"
                "留白會讓報告看起來像通過。"
            )
        scenario = SCENARIOS_BY_ID[self.scenario_id]
        return [
            {
                "scenario_id": self.scenario_id,
                "scenario_name": scenario.name,
                "summary": scenario.summary,
                "scenario_layer": scenario.layer,
                "test_layer": self.layer,
                "also_covered_by": list(scenario.also_covered_by),
                "checkpoint": result.checkpoint,
                "status": result.status,
                "evidence": result.evidence,
            }
            for result in (self._results[cp] for cp in CHECKPOINTS)
        ]


def write_results(rows: list[dict[str, Any]]) -> Path:
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    with RESULTS_PATH.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return RESULTS_PATH


# ═══════════════════════════════════════════════════════════════
# 注入輔助——只換掉「外面的世界」
# ═══════════════════════════════════════════════════════════════

#: 不含任何數字的草稿正文。
#: stub 出來的草稿沒有 A5 的 value_trace，只要正文有數字就會被數值來源檢核
#: 判成 E016（無來源業務數值）——那是 S11 要驗的事，不該污染其他每一個情境。
CLEAN_BODY_NO_NUMBERS = "壹、災情概況\n本轄目前無災情通報。\n"

BOARD_STATE_HEALTHY: dict[str, Any] = {
    "run_id": "測試颱風",
    "report_seq": 3,
    "river_levels": [{"name": "卑南溪", "station": "臺東大橋"}],
    # ⚠ 真實形狀是 list[dict]（report_composer 會對每一列 .get("級別") 等）。
    # 寫成 dict 只有在 A5 被 stub 掉時才不會炸——S06／S10 跑真 A5 就會踩到。
    "emergency_setup": [],
    "equipment_dispatch": [{"鄉鎮市": "臺東市", "消防人": 17, "消防車": 8}],
}


def emic_county_total() -> dict[str, Any]:
    from backend.services import pipeline_board_enrich as pbe

    return {
        "鄉鎮市": "臺東縣（EMIC）",
        **{field: 0 for field in pbe._DISPATCH_FIELDS},
        "搶救人數": 2, "消防人": 500, "消防車": 215,
        "rpt_time": "2026-08-27T09:00:00",
    }


class EmicCounter:
    """讓「有沒有打 EMIC」變成可斷言的事實，而不是靠人眼看程式。"""

    def __init__(self, payload: dict | None = None) -> None:
        self.calls = 0
        self._payload = payload

    def __call__(self, timeout: int = 10):
        self.calls += 1
        return dict(self._payload) if self._payload else None


def patch_board(monkeypatch, *, board_state=None, source="db", emic=None,
                board_raises: BaseException | None = None) -> EmicCounter:
    """只 stub 看板 I/O 與 EMIC 取數；enrich 與 source_policy 全走真實程式碼。

    `board_raises` 用來模擬「連看板都載入不了」（DB 掛掉），走真正的例外路徑。
    """
    from backend.services import emic_dispatch
    from backend.services import pipeline_board_enrich as pbe
    from backend.services.board_export import EocOpenStatus

    monkeypatch.delenv("EOC_PIPELINE_BOARD_ENRICH", raising=False)
    monkeypatch.delenv("EOC_EMIC_DISPATCH_FALLBACK", raising=False)

    counter = EmicCounter(emic)
    monkeypatch.setattr(emic_dispatch, "fetch_a3_taitung_total", counter)

    if board_raises is not None:
        def _boom():
            raise board_raises
        monkeypatch.setattr(pbe, "load_tables_with_fallback", _boom)
        return counter

    monkeypatch.setattr(
        pbe, "load_tables_with_fallback",
        lambda: ({"eventheader": []}, {"source_used": source, "fallback_reason": None}),
    )
    monkeypatch.setattr(
        pbe, "eoc_open_status_from_tables",
        lambda tables, **k: EocOpenStatus(is_open=True, event_id=27, latest_report_iso=None),
    )
    monkeypatch.setattr(pbe, "latest_event_seq", lambda tables: ("測試颱風", 3, 27))
    monkeypatch.setattr(
        pbe, "build_state",
        lambda tables, title, seq, header_id=None, **kwargs: dict(
            BOARD_STATE_HEALTHY if board_state is None else board_state
        ),
    )
    return counter


def patch_ai_nodes(monkeypatch, *, draft_body: str = "壹、災情概況\n本轄計 0 件。",
                   ai_down: bool = False) -> None:
    """把兩個會呼叫 LLM 的節點換掉（A5 開場白、Agent B judge）。

    **只換 LLM 呼叫本身**，A5 的組稿與 Agent B 的規則扣分都走真的程式碼——
    否則「AI 停擺時固定規則照跑」就變成 stub 自己在演。

    ⚠ 供應商一律釘死成 ollama 並連 Gemini 一起 patch。原本只 patch 了
    `call_ollama_chat`，但 A5 讀 `LLM_PROVIDER`、Agent B 讀 `AGENT_B_LLM_PROVIDER`
    來決定走哪一條；這台開發機的 env 是 `LLM_PROVIDER=gemini` 且行程內有金鑰，
    於是標著「AI 全掛」的 S06 **真的連了外部 provider**——會吃配額，更糟的是
    可能因為拿到真回應而把「AI 沒掛」測成通過（階段 7 第三輪 review M-04）。
    """
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("AGENT_B_LLM_PROVIDER", "ollama")
    # 就算 provider 被別處改回 gemini，也不能真的打出去。
    def _gemini_must_not_be_called(*a, **k):
        raise AssertionError(
            "失敗注入測試不得呼叫外部 Gemini：provider 應已釘死為 ollama。"
        )
    for target in (
        "backend.agents.a5_drafting_specialist.call_gemini_chat",
        "backend.agents.agent_b_scorer.call_gemini_chat",
    ):
        monkeypatch.setattr(target, _gemini_must_not_be_called)

    if ai_down:
        monkeypatch.setattr(
            "backend.isa.primitives.call_ollama_chat",
            lambda *a, **k: None,
        )
        monkeypatch.setattr(
            "backend.agents.a5_drafting_specialist.call_ollama_chat",
            lambda *a, **k: None,
        )
        monkeypatch.setattr(
            "backend.agents.agent_b_scorer.call_ollama_chat",
            lambda *a, **k: None,
        )
    else:
        monkeypatch.setattr(
            "backend.agents.a5_drafting_specialist.call_ollama_chat",
            lambda *a, **k: "臺東縣政府災害應變中心持續掌握災情。",
        )
        monkeypatch.setattr(
            "backend.agents.agent_b_scorer.call_ollama_chat",
            lambda *a, **k: "0.9",
        )


def valid_evidence_chunk(evidence_id: str = "EVD-20260827-BOARD-001") -> dict:
    """一筆能通過 Format Gate 的證據 chunk（欄位齊全、觀測時間新鮮）。"""
    from backend.isa.primitives import now_taipei, to_iso8601

    return {
        "evidence_id": evidence_id,
        "source_type": "Fire_Dept_Scraper",
        "observation_time": to_iso8601(now_taipei()),
        "content_summary": "臺東市南區道路積水 10 公分",
    }


def stub_a4(monkeypatch, *, chunks: list | None = None) -> None:
    """A4 會載入向量嵌入模型（離線環境跑不動），一律以固定輸出取代。

    刻意給**欄位齊全**的 chunk：讓下游的 Format Gate 走真的規則，
    而不是因為沒有證據而必然失敗。
    """
    payload = [valid_evidence_chunk()] if chunks is None else chunks
    monkeypatch.setattr(
        "backend.agents.a4_context_manager.a4_context_manager",
        lambda state: {
            "d_state_vector": {"rainfall": {}},
            "diff_log": [],
            "evidence_chunks": list(payload),
            "degradation_report": {"fallback_used": False},
        },
    )


def stub_a5(monkeypatch, *, body: str) -> None:
    """固定草稿內容（受測對象不是組稿本身時使用）。"""
    monkeypatch.setattr(
        "backend.agents.a5_drafting_specialist.a5_drafting_specialist",
        lambda state: {"draft_report": {
            "title": "災害應變中心處置報告",
            "body": body,
            "generated_at": "2026-08-27T09:02:00+08:00",
        }},
    )


def minimal_data(*, a1_status: dict | None = None) -> dict:
    """首頁送進 run_pipeline 的最小 data payload。

    `a1_status` 對應 `/api/data` 回的 `dataStatus.a1`，是路徑乙還原氣象降級的來源
    （備援判定本身發生在 Node 端，見 dashboard_payload.weather_degradations_from_data_status）。
    """
    data: dict[str, Any] = {
        "rainfall": [],
        "wind": [],
        # 給一筆真實災情列：raw_evidence 全空會讓 A3 直接發 E001（那是另一個情境），
        # 本組情境要測的是各自的失敗模式，不是「什麼都沒有」。
        "disasters": [{
            "category": "淹水",
            "content": "臺東市南區道路積水 10 公分",
            "department": "臺東縣消防局",
            "timestamp": "2026-08-27 08:50:00",
        }],
        "eventName": "測試颱風",
    }
    if a1_status is not None:
        data["dataStatus"] = {"a1": a1_status}
    return data


def ledger_alarms(db_path) -> list[dict]:
    import sqlite3

    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute("SELECT * FROM run_alarms")]


def audit_events_of(run_id: str) -> list[dict]:
    """取出這一報的稽核事件。

    ⚠ 稽核事件裡的鍵是 `runId`（駝峰，見 `audit_events.py` 的 payload），
    不是 DB 欄位的 `run_id`。用錯會安靜地回空陣列，看起來像「沒有稽核紀錄」。
    """
    from backend.services.audit_ledger import read_ledger

    return [
        entry["event"] for entry in read_ledger()
        if entry["event"].get("runId") == run_id
    ]
