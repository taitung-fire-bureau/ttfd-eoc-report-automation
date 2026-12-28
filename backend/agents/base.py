"""
backend/agents/base.py

統一的 Agent 契約定義（L1 模組化改善，2026-04-13 導入）。

現有 7 個 Agent 為同步函數型（`def`, not `async def`），
接收 EOCState、回傳 dict（LangGraph reducer 自動合併到主狀態）。

為保留相容性並鼓勵更好的結構，本模組同時支援：

    (a) 函數型 Agent  →  AgentFn 型別別名（現有 7 個 Agent 皆符合）
    (b) 類別型 Agent  →  BaseAgent Protocol（推薦用於新 Agent）

新 Agent（A6 Human Coordinator、Privacy Agent 等）建議採用類別型，
好處：
  - 可持有內部狀態（如 WebSocket 連線、LLM client）
  - 有 `name` 屬性便於 logging / 觀測性 / registry
  - 與 LangGraph Node 直接相容（Node 只要求 callable）

兩者在 workflow.py 的 add_node() 用法完全相同，可並存。
"""

from __future__ import annotations

from typing import Callable, Protocol, runtime_checkable

from backend.graph.state import EOCState

# ── 函數型 Agent 型別別名 ─────────────────────────────────
#
# 用途：描述現有 7 個 Agent 的簽名；型別檢查與 IDE 自動完成用。
#
# 範例（現有 a1_cwa_agent）:
#     def a1_cwa_agent(state: EOCState) -> dict:
#         ...
#         return {"raw_evidence": [...], "active_errors": [...]}

AgentFn = Callable[[EOCState], dict]


# ── 類別型 Agent 契約（Protocol）──────────────────────────


@runtime_checkable
class BaseAgent(Protocol):
    """類別型 Agent 的契約。

    推薦用於新 Agent（例：A6 Human Coordinator、Privacy Agent）。
    使用 ``@runtime_checkable`` 讓 ``isinstance(agent, BaseAgent)`` 可用。

    契約：

        name: str
            Agent 識別名稱，應與 ``workflow.py::add_node()`` 的節點名稱一致。

        __call__(state: EOCState) -> dict
            執行 Agent 邏輯。必須是同步函數（與現有 Agent 一致，避免
            LangGraph 混用 async/sync 造成額外複雜度）。

            回傳值只包含「本 Agent 要更新的欄位」的 dict，
            例：``{"hard_gate_triggered": False, "human_decision": "approve"}``。
            LangGraph reducer 會自動合併到主狀態（累加 list、OR boolean 等）。

    範例：

        from backend.agents.base import BaseAgent
        from backend.graph.state import EOCState

        class A6HumanCoordinator:
            name = "a6_human_coordinator"

            def __init__(self, notifier):
                self._notifier = notifier

            def __call__(self, state: EOCState) -> dict:
                decision = self._notifier.wait_for_human(state)
                return {
                    "hard_gate_triggered": False,
                    "human_decision": decision,
                }

        # 模組級匯出（workflow.py 直接 import 使用）
        a6_human_coordinator = A6HumanCoordinator(notifier=...)

        # 自動符合契約
        assert isinstance(a6_human_coordinator, BaseAgent)
    """

    name: str

    def __call__(self, state: EOCState) -> dict:
        ...


__all__ = ["AgentFn", "BaseAgent"]
