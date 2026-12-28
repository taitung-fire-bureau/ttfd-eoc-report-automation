"""
tests/unit/test_agents_conform.py

驗證所有 Agent 符合 backend/agents/base.py 定義的契約。

強化檢查（2026-04-13 依 外部對抗式審查 修正）：
- 使用 `inspect.get_type_hints()` 解析實際型別（而非字串匹配）
- 參數型別必須為 `EOCState`（拒絕 `dict` 等寬鬆型別）
- Agent 必須為同步函數（拒絕 coroutine）
- 回傳型別必須為 `dict`
- Negative tests：刻意錯誤的 stub 必須被拒絕

目的：
- 契約要「真的有強制」而非「文檔宣稱」
- 新 Agent 寫錯格式時在 pytest 立刻失敗，不拖到 LangGraph 執行時期

2026-04-13 L1 模組化改善 + adversarial review 修正
"""

from __future__ import annotations

import inspect
from typing import get_type_hints

import pytest

from backend.agents.base import AgentFn, BaseAgent
from backend.graph.state import EOCState
from backend.agents import (
    a1_cwa_agent,
    a2_fire_dept_scraper,
    a3_anomaly_auditor,
    a4_context_manager,
    a5_drafting_specialist,
    agent_b_scorer,
    format_validation_gate,
)


# ── 現有 7 個函數型 Agent 清單 ───────────────────────────
EXISTING_FUNCTION_AGENTS = [
    ("a1_cwa_agent", a1_cwa_agent.a1_cwa_agent),
    ("a2_fire_dept_scraper", a2_fire_dept_scraper.a2_fire_dept_scraper),
    ("a3_anomaly_auditor", a3_anomaly_auditor.a3_anomaly_auditor),
    ("a4_context_manager", a4_context_manager.a4_context_manager),
    ("a5_drafting_specialist", a5_drafting_specialist.a5_drafting_specialist),
    ("agent_b_scorer", agent_b_scorer.agent_b_scorer),
    ("format_validation_gate", format_validation_gate.format_validation_gate),
]


# ══ 核心輔助函式 ═════════════════════════════════════════


def _get_callable_signature(obj):
    """取得 callable 的簽名與 resolved type hints。

    對函數：直接檢查。
    對 class instance：檢查其 __call__ 方法（跳過 self）。
    """
    if inspect.isfunction(obj) or inspect.isbuiltin(obj):
        target = obj
    elif hasattr(obj, "__call__") and not inspect.isclass(obj):
        target = obj.__call__
    else:
        target = obj

    sig = inspect.signature(target)
    # get_type_hints 會解析字串 annotation（如 from __future__ 場景）
    try:
        hints = get_type_hints(target)
    except Exception:
        hints = {}
    return sig, hints, target


def _required_params(sig: inspect.Signature, skip_self: bool = False):
    """取得必填位置參數（排除預設值、*args、**kwargs，可選排除 self）。"""
    params = []
    for i, p in enumerate(sig.parameters.values()):
        if skip_self and i == 0 and p.name == "self":
            continue
        if p.default is not inspect.Parameter.empty:
            continue
        if p.kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.POSITIONAL_ONLY,
        ):
            params.append(p)
    return params


# ══ 函數型 Agent：強化契約測試 ═══════════════════════════


@pytest.mark.parametrize("name,agent_fn", EXISTING_FUNCTION_AGENTS)
def test_function_agent_is_callable(name, agent_fn):
    """Agent 必須 callable。"""
    assert callable(agent_fn), f"{name} 不是 callable"


@pytest.mark.parametrize("name,agent_fn", EXISTING_FUNCTION_AGENTS)
def test_function_agent_is_not_coroutine(name, agent_fn):
    """Agent 必須是同步函數（LangGraph 節點避免 async/sync 混用）。"""
    assert not inspect.iscoroutinefunction(agent_fn), (
        f"{name} 不應為 async function；LangGraph 節點應同步執行"
    )


@pytest.mark.parametrize("name,agent_fn", EXISTING_FUNCTION_AGENTS)
def test_function_agent_has_single_state_parameter(name, agent_fn):
    """Agent 必須接收恰好 1 個必填位置參數。"""
    sig, _, _ = _get_callable_signature(agent_fn)
    required = _required_params(sig)
    assert len(required) == 1, (
        f"{name} 應有恰好 1 個必填參數，實際 {len(required)}: "
        f"{[p.name for p in required]}"
    )


@pytest.mark.parametrize("name,agent_fn", EXISTING_FUNCTION_AGENTS)
def test_function_agent_state_param_is_eocstate(name, agent_fn):
    """Agent 的 state 參數必須標註為 EOCState（非寬鬆 dict）。

    使用 get_type_hints() 解析真實型別，避免字串匹配漏判。
    """
    sig, hints, _ = _get_callable_signature(agent_fn)
    required = _required_params(sig)
    state_param = required[0]
    resolved = hints.get(state_param.name)

    assert resolved is EOCState, (
        f"{name} 的參數 '{state_param.name}' 必須標註為 EOCState，"
        f"實際為: {resolved}。寬鬆的 dict 會讓狀態形狀漂移，"
        f"導致 LangGraph 執行時期才發現 key 缺失。"
    )


@pytest.mark.parametrize("name,agent_fn", EXISTING_FUNCTION_AGENTS)
def test_function_agent_returns_dict(name, agent_fn):
    """Agent 回傳型別必須為 dict（LangGraph reducer 合併用）。"""
    _, hints, _ = _get_callable_signature(agent_fn)
    return_type = hints.get("return")

    assert return_type is dict, (
        f"{name} 回傳型別必須為 dict，實際為: {return_type}。"
        f"回傳 None 或其他型別會導致 LangGraph 狀態合併失敗。"
    )


# ══ 類別型 Agent Protocol：基本屬性檢查 ═════════════════


class _StubClassAgent:
    """符合契約的最小實作。"""

    name = "stub_agent"

    def __call__(self, state: EOCState) -> dict:
        return {}


class _StubMissingName:
    """缺少 name 屬性。"""

    def __call__(self, state: EOCState) -> dict:
        return {}


class _StubNotCallable:
    """缺少 __call__ 方法。"""

    name = "not_callable"


def test_base_agent_protocol_accepts_conforming_class():
    """符合契約的類別型 Agent 應通過 isinstance 檢查。"""
    assert isinstance(_StubClassAgent(), BaseAgent)


def test_base_agent_protocol_rejects_missing_name():
    """缺少 name 屬性的類別應被 Protocol 拒絕。"""
    assert not isinstance(_StubMissingName(), BaseAgent)


def test_base_agent_protocol_rejects_non_callable():
    """缺少 __call__ 的類別應被 Protocol 拒絕。"""
    assert not isinstance(_StubNotCallable(), BaseAgent)


# ══ 類別型 Agent：簽名強制檢查（補 Protocol 的淺層缺陷）═


def _assert_class_agent_signature(agent_instance, context: str = ""):
    """對類別型 Agent 的 __call__ 做嚴格簽名檢查。

    外部對抗式審查 指出 runtime_checkable Protocol 只做
    attribute-presence check；此函式補上真正的簽名驗證。
    """
    assert hasattr(agent_instance, "name"), f"{context}: 缺少 name 屬性"
    assert isinstance(agent_instance.name, str), f"{context}: name 必須為 str"

    call_method = agent_instance.__call__

    assert not inspect.iscoroutinefunction(call_method), (
        f"{context}: __call__ 不應為 async（LangGraph 節點應同步）"
    )

    sig = inspect.signature(call_method)
    # bound method 已自動跳過 self，直接取必填位置參數
    required = _required_params(sig)
    assert len(required) == 1, (
        f"{context}: __call__ 應有 1 個必填參數，實際 {len(required)}"
    )

    try:
        hints = get_type_hints(call_method)
    except Exception:
        hints = {}

    state_hint = hints.get(required[0].name)
    assert state_hint is EOCState, (
        f"{context}: __call__ 第一參數必須為 EOCState，實際 {state_hint}"
    )

    return_hint = hints.get("return")
    assert return_hint is dict, (
        f"{context}: __call__ 回傳必須為 dict，實際 {return_hint}"
    )


def test_class_agent_strict_signature_accepts_good_stub():
    """符合契約的類別型 Agent 應通過嚴格簽名檢查。"""
    _assert_class_agent_signature(_StubClassAgent(), "_StubClassAgent")


# ── Negative tests：刻意錯誤的 stub 必須被拒絕 ────────────


class _BadAsyncCallAgent:
    name = "bad_async"

    async def __call__(self, state: EOCState) -> dict:
        return {}


class _BadWrongArityAgent:
    name = "bad_arity"

    def __call__(self, state: EOCState, extra) -> dict:
        return {}


class _BadWrongParamTypeAgent:
    name = "bad_param_type"

    def __call__(self, state: dict) -> dict:
        return {}


class _BadWrongReturnTypeAgent:
    name = "bad_return_type"

    def __call__(self, state: EOCState) -> str:
        return ""


def test_strict_signature_rejects_async_call():
    """async __call__ 應被拒絕。"""
    with pytest.raises(AssertionError, match="async"):
        _assert_class_agent_signature(_BadAsyncCallAgent(), "_BadAsyncCallAgent")


def test_strict_signature_rejects_wrong_arity():
    """多參數 __call__ 應被拒絕。"""
    with pytest.raises(AssertionError, match="1 個必填"):
        _assert_class_agent_signature(
            _BadWrongArityAgent(), "_BadWrongArityAgent"
        )


def test_strict_signature_rejects_wrong_param_type():
    """state: dict（非 EOCState）應被拒絕。"""
    with pytest.raises(AssertionError, match="EOCState"):
        _assert_class_agent_signature(
            _BadWrongParamTypeAgent(), "_BadWrongParamTypeAgent"
        )


def test_strict_signature_rejects_wrong_return_type():
    """回傳非 dict 應被拒絕。"""
    with pytest.raises(AssertionError, match="dict"):
        _assert_class_agent_signature(
            _BadWrongReturnTypeAgent(), "_BadWrongReturnTypeAgent"
        )


# ══ AgentFn 型別別名 ═════════════════════════════════════


def test_agent_fn_alias_exists():
    """AgentFn 型別別名應可匯入。"""
    assert AgentFn is not None
