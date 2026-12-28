"""
A4 Context Manager — 情境狀態管理員（LangGraph orchestrator）。

audit §3.3（2026-05-16）：從 507 行瘦身為 orchestrator-only。
業務邏輯抽到 backend/services/：
- d_state_extractor.py  — extract_d_state / aggregate / delta hours / run_degradation_check
- diff_log_builder.py   — compute_diff_log / make_diff_entry / embed_evidence_chunks
- d_state_postgres.py   — persist_to_postgres / load_previous_d_state_from_db（feature flagged）

職責：
1. 從 raw_evidence 提取 D State Vector
2. 比對 previous_d_state，產製跨報次 Diff Log
3. 將 Evidence 向量嵌入 → evidence_chunks（供 A5 RAG）
4. 第二路徑降級檢查
5. （feature flag）持久化至 PostgreSQL
"""
from __future__ import annotations

import logging
from typing import Optional

from backend.config import settings
from backend.graph.state import EOCState

# Back-compat re-exports（外部測試可能還 from a4_context_manager import 這些）
from backend.services.d_state_extractor import (  # noqa: F401
    DEFAULT_PREVIOUS_DELTA_HOURS,
)
from backend.services.d_state_extractor import (
    aggregate_evidence_fields as _aggregate_evidence_fields,
)
from backend.services.d_state_extractor import (
    aggregate_previous_fields as _aggregate_previous_fields,
)
from backend.services.d_state_extractor import (
    compute_previous_delta_hours as _compute_previous_delta_hours,
)
from backend.services.d_state_extractor import (
    extract_d_state as _extract_d_state,
)
from backend.services.d_state_extractor import (
    run_degradation_check as _run_degradation_check,
)

# Back-compat：tests 會 monkeypatch a4.psycopg2 / a4._ensure_tables
from backend.services.d_state_postgres import (  # noqa: F401  # noqa: F401
    _ensure_tables,
    load_previous_d_state_from_db,
    psycopg2,
)
from backend.services.d_state_postgres import (
    persist_to_postgres as _persist_to_postgres,
)
from backend.services.cross_report_checks import (
    _normalize_event,
    compute_report_observation_time,
    event_key_of,
    extract_cumulative_snapshot,
    make_skip,
)
from backend.services.degradation import BY_KEY_REUSE_FIELDS, degrade_by_key
from backend.services.diff_log_builder import (  # noqa: F401
    _get_embedding_model,
)
from backend.services.diff_log_builder import (
    compute_diff_log as _compute_diff_log,
)
from backend.services.diff_log_builder import (
    embed_evidence_chunks as _embed_evidence_chunks,
)
from backend.services.diff_log_builder import (
    make_diff_entry as _make_diff_entry,
)

logger = logging.getLogger(__name__)


def _guard_previous_d_state(state: EOCState, previous: Optional[dict]) -> tuple:
    # 四個使用點必須共用同一份判定，否則差異日誌與降級延用可能各信不同事件。
    if not previous:
        return previous, None
    current_event = _normalize_event(event_key_of(state))
    cumulative = previous.get("cumulative") if isinstance(previous, dict) else None
    previous_event = _normalize_event(
        cumulative.get("event_key") if isinstance(cumulative, dict) else None)
    if not current_event:
        reason, detail = "no_event_key", "本報認不出事件身分，A4 拒用上一報快照。"
    elif not previous_event:
        reason, detail = "previous_no_event_key", "上一報快照缺乏有效 cumulative.event_key，A4 無法證明同事件，拒用。"
    elif current_event != previous_event:
        reason, detail = "event_switched", "本報與上一報快照事件不同，A4 拒用上一報快照。"
    else:
        return previous, None
    return None, make_skip(reason, detail, "A4")


def a4_context_manager(state: EOCState) -> dict:
    """LangGraph Node：A4 Context Manager。"""
    raw_evidence: list = state.get("raw_evidence", [])
    previous_d_state: Optional[dict] = state.get("previous_d_state")
    previous_d_state, previous_skip = _guard_previous_d_state(state, previous_d_state)
    run_id: str = state.get("run_id", "")

    logger.info(f"[A4] 開始情境狀態管理，run_id={run_id}，evidence={len(raw_evidence)} 筆")

    # 1. 提取 D State Vector（原始 — 含本次資料的缺口）
    d_state = _extract_d_state(raw_evidence)

    # 1b. 跨報比對所需欄位（DEVLOG-056）：本報快照存進 d_state_vector，
    # dashboard 存回 report-state snapshot → 下一報 A3 讀 previous_d_state 比對。
    # extract_cumulative_snapshot 與 A3 共用同一函式，保證「存的＝比的」。
    d_state["cumulative"] = extract_cumulative_snapshot(state, raw_evidence)
    report_obs_time = compute_report_observation_time(raw_evidence)
    if report_obs_time:
        d_state["report_observation_time"] = report_obs_time

    # 2. 產製 Diff Log（用原始 d_state 比對 — 讓 diff log 仍能反映「站 X 本次未回報」）
    diff_entries = _compute_diff_log(previous_d_state, d_state, run_id)

    # 3. 向量嵌入 Evidence Chunks
    evidence_chunks = _embed_evidence_chunks(raw_evidence)

    # 4. D3 by-key reuse：dict-valued IMPORTANT 欄位（wind_speed by-station）以 previous 補缺口。
    # rainfall 為 SECONDARY 不在 BY_KEY_REUSE_FIELDS（F2 設計，snapshot 不可延用）。
    delta_hours = _compute_previous_delta_hours(raw_evidence, previous_d_state)
    reused_by_key: dict = {}
    for field_name in BY_KEY_REUSE_FIELDS:
        current_map = d_state.get(field_name) if isinstance(d_state.get(field_name), dict) else None
        previous_map = (previous_d_state or {}).get(field_name)
        if not previous_map:
            continue
        merged, reused = degrade_by_key(current_map or {}, previous_map, delta_hours)
        d_state[field_name] = merged
        if reused:
            reused_by_key[field_name] = reused

    # 5. 第二路徑降級檢查
    # F6: 傳 report_seq 讓早期報合理；D3: 合併 by-key reuse 結果
    degradation_report = _run_degradation_check(
        raw_evidence,
        previous_d_state,
        report_seq=state.get("report_seq"),
    )
    if reused_by_key:
        degradation_report["reused_by_key"] = reused_by_key
        degradation_report["fallback_used"] = True
    if previous_skip:
        degradation_report["previous_snapshot_guard"] = previous_skip

    # 6. 持久化（audit §3.11 feature flag — 預設 false 不會跑到）
    if getattr(settings, "USE_POSTGRES_D_STATE", False):
        try:
            _persist_to_postgres(d_state, diff_entries, run_id)
        except Exception as e:
            logger.error(f"[A4] 持久化失敗（不阻斷）：{e}")

    by_key_count = sum(len(v) for v in reused_by_key.values()) if reused_by_key else 0
    logger.info(
        f"[A4] 完成。rainfall={len(d_state['rainfall'])} 鄉鎮，"
        f"diff_entries={len(diff_entries)}，chunks={len(evidence_chunks)}，"
        f"degradation fallback_used={degradation_report['fallback_used']}，"
        f"by_key_reused={by_key_count}"
    )

    return {
        # 此欄沒有加法 reducer，保留 A3 的 skip 才不會把先前未檢查的理由洗掉。
        **({"cross_report_skips": list(state.get("cross_report_skips") or []) + [previous_skip]}
           if previous_skip else {}),
        "d_state_vector": d_state,
        "diff_log": diff_entries,
        "evidence_chunks": evidence_chunks,
        "degradation_report": degradation_report,
    }
