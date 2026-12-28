"""
A2 Fire Dept Scraper — 消防局 EOC 看板採集員
依據：multi_agent_architecture.md v1.1，第二章 Agent 角色定義
BDD：features/a2_fire_dept_scraper.feature
TDD：tests/unit/test_a2_scraper.py

資料來源：消防局 EOC 看板（HTTP JSON）
看板欄位：category / content / department / timestamp
"""

import logging
from datetime import datetime
from typing import Optional

import requests

from backend.utils.public_errors import public_reason
from backend.config import settings
from backend.graph.state import EOCState, EvidenceMetadata
from backend.isa.primitives import (
    check_time_order,
    compute_sha256,
    create_error,
    fetch_with_retry,
    generate_evidence_id,
    now_taipei,
)
from backend.models.evidence import EvidenceRecord, SourceDescriptor
from backend.services.rate_limiter import get_default_limiter
from backend.services.schema_drift import (
    TTFD_BOARD_SCHEMA,
    detect_schema_drift,
    summarize_drift,
)
from backend.services.source_policy import resolve_mode

# audit §3.9：TZ_TAIPEI 改用集中模組
from backend.utils.time_utils import TZ_TAIPEI

logger = logging.getLogger(__name__)

BOARD_TIMESTAMP_FMT = "%Y-%m-%d %H:%M:%S"
SUMMARY_MAX_CONTENT_LEN = 50   # content 截斷長度


# ── LangGraph Node ──────────────────────────────────────────

def a2_fire_dept_scraper(state: EOCState) -> dict:
    """
    LangGraph Node：A2 Fire Dept Scraper

    職責：
    1. 呼叫消防局 EOC 看板 API 取得各單位災情通報
    2. 計算 SHA-256 存證
    3. 封裝為標準 EvidenceMetadata
    4. 偵測異常（E001 / E002 / E003）
    5. 更新 EOCState（累加至既有 raw_evidence）
    """
    run_id = state.get("run_id", "")
    logger.info(f"[A2] 開始採集消防局看板，run_id={run_id}")

    collection_time = now_taipei()
    evidence_list: list[EvidenceMetadata] = []
    errors: list = []   # 只收集本 Agent 新增的錯誤；既有錯誤由 Annotated reducer 保留
    idx = {"n": 1}

    # ── 採集看板資料 ─────────────────────────────────────────

    raw_board = fetch_with_retry(
        lambda: _call_board_api(),
        max_retries=settings.FETCH_MAX_RETRIES,
        wait_seconds=settings.FETCH_WAIT_SECONDS,
    )

    if raw_board is None:
        errors.append(create_error("E001", "P1", "消防局看板 API 連續 3 次失敗"))
        logger.error("[A2] E001 觸發：看板 API 失敗")
    else:
        # B2: schema drift 偵測
        drift_events = detect_schema_drift(raw_board, TTFD_BOARD_SCHEMA)
        if drift_events:
            summary = summarize_drift(drift_events, TTFD_BOARD_SCHEMA.source_name) or "schema drift"
            has_critical = any(e.critical for e in drift_events)
            severity = "P2" if has_critical else "P3"
            logger.warning(f"[A2] E007 schema drift（{severity}）：{summary}")
            errors.append(create_error("E007", severity, summary))

        disasters = raw_board.get("disasters", [])
        logger.info(f"[A2] 取得 {len(disasters)} 筆災情通報")

        for item in disasters:
            ev, errs = _build_fire_evidence(
                item, collection_time, idx["n"], run_id=run_id
            )
            if ev:
                evidence_list.append(ev)
                idx["n"] += 1
            errors.extend(errs)

    # ── 判斷 Hard Gate ──────────────────────────────────────

    hard_gate = any(
        err["severity"] in ("P1", "P2") and not err["resolved"]
        for err in errors
    )

    logger.info(
        f"[A2] 完成。evidence={len(evidence_list)} 筆，"
        f"errors={len(errors)}，hard_gate={hard_gate}"
    )

    return {
        "raw_evidence": evidence_list,
        "active_errors": errors,
        "hard_gate_triggered": hard_gate,
    }


# ── API 呼叫 ────────────────────────────────────────────────

def _call_board_api() -> dict:
    """呼叫消防局看板 JSON 端點，回傳完整 JSON。

    送出前先 acquire 一個 token（TODO-C2 爬蟲限流保護），
    避免 retry burst / 平行 run 把 TTFD 端點打爆。
    """
    waited = get_default_limiter().acquire("ttfd_board")
    if waited > 0:
        logger.info(f"[A2] 限流等待 {waited:.2f}s 後送出請求")
    url = settings.FIRE_DEPT_BOARD_URL
    resp = requests.get(url, timeout=settings.AGENT_TIMEOUT_SEC)
    resp.raise_for_status()
    return resp.json()


# ── Evidence 建立 ────────────────────────────────────────────

def _build_fire_evidence(
    item: dict,
    collection_time: datetime,
    index: int,
    run_id: str = "",
) -> tuple[Optional[EvidenceMetadata], list]:
    """
    從看板單筆資料建立 EvidenceRecord
    回傳：(EvidenceMetadata | None, [errors])
    """
    errors = []

    # 解析 observation_time
    obs_time = _parse_board_timestamp(item.get("timestamp"))
    if obs_time is None:
        errors.append(create_error(
            "E002", "P2",
            f"timestamp 解析失敗：{item.get('timestamp')} "
            f"（{item.get('category', '未知類別')} / {item.get('department', '')}）"
        ))
        return None, errors

    # E003：時間排序
    if check_time_order(obs_time, collection_time):
        errors.append(create_error(
            "E003", "P2",
            f"{item.get('category')} observation_time({obs_time}) > collection_time({collection_time})"
        ))
        return None, errors

    content_raw = {
        "category":   item.get("category", ""),
        "content":    item.get("content", ""),
        "department": item.get("department", ""),
        "timestamp":  item.get("timestamp", ""),
    }

    # DEVLOG-058：看板 web 在 registry 是 disasters 的第三順位備援（DB→TSV→web），
    # 原本硬寫 primary 是錯標；模式與降級理由一律查 registry。
    source_mode, fallback_reason = resolve_mode("disasters", source_system="TTFD_BOARD_WEB")

    try:
        record = EvidenceRecord(
            evidence_id=generate_evidence_id("Fire_Dept_Scraper", index),
            source_type="Fire_Dept_Scraper",
            source_path=settings.FIRE_DEPT_BOARD_URL,
            observation_time=obs_time,
            collection_time=collection_time,
            sha256_hash=compute_sha256(content_raw),
            content_raw=content_raw,
            content_summary=_summarize_fire(content_raw),
            source=SourceDescriptor(
                source_system="TTFD_BOARD_WEB",
                source_mode=source_mode,
                fallback_reason=fallback_reason,
                source_locator=settings.FIRE_DEPT_BOARD_URL,
                source_field="content",
                source_record_id=f"{item.get('category', '')}#{item.get('timestamp', '')}",
                observation_time=obs_time,
                fetched_at=collection_time,
                workflow_run_id=run_id,
            ),
        )
        return record.to_evidence_metadata(), errors

    except Exception as e:
        errors.append(create_error("E002", "P2", public_reason(e)))
        return None, errors


# ── 輔助函式 ────────────────────────────────────────────────

def _parse_board_timestamp(ts) -> Optional[datetime]:
    """
    將看板 timestamp（'2026-01-22 13:42:55'）解析為台灣時區 datetime
    解析失敗或 None 回傳 None
    """
    if not ts:
        return None
    try:
        naive = datetime.strptime(str(ts), BOARD_TIMESTAMP_FMT)
        return naive.replace(tzinfo=TZ_TAIPEI)
    except (ValueError, TypeError):
        return None


def _summarize_fire(data: dict) -> str:
    """生成看板摘要（供 A5 來源標註用）"""
    category   = data.get("category", "未知類別")
    department = data.get("department", "")
    content    = data.get("content", "")

    snippet = content[:SUMMARY_MAX_CONTENT_LEN]
    if len(content) > SUMMARY_MAX_CONTENT_LEN:
        snippet += "…"

    parts = [category]
    if department:
        parts.append(department)
    if snippet:
        parts.append(snippet)

    return "｜".join(parts)
