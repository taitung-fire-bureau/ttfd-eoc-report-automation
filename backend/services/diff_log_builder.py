"""
Diff Log 產製 + Evidence 嵌入（audit §3.3 — 從 a4_context_manager 抽出）。

對應原 a4_context_manager.py 內：
- _compute_diff_log
- _make_diff_entry
- _embed_evidence_chunks
- _get_embedding_model
"""
from __future__ import annotations

import logging
from typing import List, Optional

from backend.graph.state import DiffLogEntry, DStateVector
from backend.utils.time_utils import now_taipei, to_iso8601

logger = logging.getLogger(__name__)


def compute_diff_log(
    previous: Optional[dict],
    current: DStateVector,
    run_id: str,
) -> List[DiffLogEntry]:
    """比對 previous_d_state 與 current d_state，對每個有變化的欄位產一筆 DiffLogEntry。

    第一次執行（previous 為 None）回傳空清單。
    """
    if not previous:
        return []

    entries: List[DiffLogEntry] = []
    idx = 1
    timestamp = to_iso8601(now_taipei())

    # 雨量（各鄉鎮）
    prev_rainfall: dict = previous.get("rainfall", {})
    curr_rainfall: dict = current.get("rainfall", {})
    all_townships = sorted(set(prev_rainfall) | set(curr_rainfall))

    for township in all_townships:
        prev_val = prev_rainfall.get(township)
        curr_val = curr_rainfall.get(township)
        if prev_val != curr_val:
            entries.append(make_diff_entry(
                snapshot_id=f"SNAP-{run_id}-rainfall-{idx:03d}",
                timestamp=timestamp,
                original_text=(f"{township} 雨量：{prev_val}mm"
                               if prev_val is not None else f"{township} 雨量：無資料"),
                modified_text=(f"{township} 雨量：{curr_val}mm"
                               if curr_val is not None else f"{township} 雨量：無資料"),
            ))
            idx += 1

    # power_outage
    prev_power = previous.get("power_outage", 0)
    curr_power = current.get("power_outage", 0)
    if prev_power != curr_power:
        entries.append(make_diff_entry(
            snapshot_id=f"SNAP-{run_id}-power-{idx:03d}",
            timestamp=timestamp,
            original_text=f"停電戶數：{prev_power}戶",
            modified_text=f"停電戶數：{curr_power}戶",
        ))
        idx += 1

    # evacuation
    prev_evac = previous.get("evacuation", 0)
    curr_evac = current.get("evacuation", 0)
    if prev_evac != curr_evac:
        entries.append(make_diff_entry(
            snapshot_id=f"SNAP-{run_id}-evacuation-{idx:03d}",
            timestamp=timestamp,
            original_text=f"撤離收容人數：{prev_evac}人",
            modified_text=f"撤離收容人數：{curr_evac}人",
        ))

    return entries


def make_diff_entry(
    snapshot_id: str,
    timestamp: str,
    original_text: str,
    modified_text: str,
) -> DiffLogEntry:
    """建立系統自動產生的 DiffLogEntry。"""
    return {
        "snapshot_id": snapshot_id,
        "user_id": "system",
        "timestamp": timestamp,
        "original_text": original_text,
        "modified_text": modified_text,
        "mod_reason_tag": "資料更新",
        "context_vector": [],
    }


# ── Evidence Chunks 嵌入 ─────────────────────────────────────────


def _chunk_base(ev: dict) -> dict:
    """組出 chunk 的 metadata 部分（不含 vector）。

    這些欄位是 Format Gate 驗證與 A5 sources 清單真正需要的；vector 目前
    下游並無消費者（A5 用 raw_evidence/d_state、Agent B 用 content_summary）。
    """
    return {
        "evidence_id": ev.get("evidence_id", ""),
        "source_type": ev.get("source_type", ""),
        "content_summary": ev.get("content_summary", ""),
        "observation_time": ev.get("observation_time", ""),
        "source_path": ev.get("source_path", ""),
        "source": ev.get("source"),
        "sha256_hash": ev.get("sha256_hash", ""),
        "collection_time": ev.get("collection_time", ""),
    }


def embed_evidence_chunks(raw_evidence: list) -> list:
    """將每筆 Evidence 的 content_summary 嵌入為向量，供 A5 RAG。

    降級策略（重要）：嵌入模型不可用（例如所用的 Python 未安裝
    sentence_transformers）或單筆 encode 失敗時，**仍為每筆證據建出 chunk，
    只是省略 `vector` 欄位**——不再回傳空清單。原因：vector 目前無下游消費者，
    但 Format Gate 與 A5 需要 chunk 的 metadata；若回空清單會讓整條工作流卡在
    Format Gate「無任何 Evidence Chunks」而產不出報告。

    只有在 `raw_evidence` 本身為空（真的沒採到資料）時才回傳 []。
    """
    if not raw_evidence:
        return []

    # 先嘗試載入模型；載入失敗 → 全體降級為「無向量 chunk」（不阻斷報告產生）。
    try:
        model = _get_embedding_model()
    except Exception as e:
        logger.warning(
            f"[diff_log] 嵌入模型不可用，向量嵌入降級（不影響文字報告）：{e}。"
            f"請確認所用 Python 已安裝 sentence_transformers 且模型已快取。"
        )
        return [_chunk_base(ev) for ev in raw_evidence]

    chunks = []
    encode_failures = 0
    for ev in raw_evidence:
        chunk = _chunk_base(ev)
        try:
            raw_vec = model.encode(chunk["content_summary"])
            chunk["vector"] = raw_vec.tolist() if hasattr(raw_vec, "tolist") else list(raw_vec)
        except Exception as e:  # 單筆失敗只略過該筆向量，其餘照常
            encode_failures += 1
            logger.warning(f"[diff_log] 單筆 Evidence 嵌入失敗（省略 vector）：{e}")
        chunks.append(chunk)

    if encode_failures:
        logger.info(
            f"[diff_log] 嵌入完成：{len(chunks)} 個 Evidence Chunks（其中 {encode_failures} 筆無向量）"
        )
    else:
        logger.info(f"[diff_log] 嵌入完成：{len(chunks)} 個 Evidence Chunks")
    return chunks


def _get_embedding_model():
    """取得 SentenceTransformer 模型（延遲載入，方便 mock）。"""
    from sentence_transformers import SentenceTransformer

    from backend.config import settings
    return SentenceTransformer(settings.EMBEDDING_MODEL)
