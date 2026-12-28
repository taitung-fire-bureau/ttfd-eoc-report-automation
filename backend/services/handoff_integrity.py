"""
Handoff Integrity — 跨階段交棒新鮮度檢查（DEVLOG-002）

問題：災情報告有時效性。A5 起草後，若上游 A1/A2 的採集資料又變了
（resume、重新採集、補抓），草稿就可能「基於過期資料」，但現有流程看不出來。

做法（靈感來自 ARS 的 verification_status / content_hash / staleness 偵測）：
1. 把 A1/A2 產出的 raw_evidence 壓成一個「證據指紋」(evidence fingerprint)。
2. A5 起草時把當下的指紋蓋在草稿上 (upstream_evidence_hash)。
3. 任何消費端（Agent B / A6 / dashboard KPI）都能呼叫 evaluate_draft_freshness：
   - 指紋相同  → VERIFIED（草稿仍反映最新採集資料）
   - 指紋不同  → STALE（上游已變動，草稿過期，應提醒重跑）
   - 草稿未蓋章 → UNVERIFIED（本功能上線前的舊草稿，無法判斷）

本模組為**純函式**：不改 LangGraph routing、不呼叫外部服務，易測、行為可預測。
不從 backend/services 反向 import backend/agents（維持既有依賴方向）。
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional, Sequence

# 新鮮度狀態（對齊 ARS verification_status 語義）
VERIFIED = "VERIFIED"      # 草稿指紋 == 當前上游指紋
STALE = "STALE"            # 草稿指紋 != 當前上游指紋（上游已變動）
UNVERIFIED = "UNVERIFIED"  # 草稿未蓋章或無草稿，無法判斷

_TAIPEI = timezone(timedelta(hours=8))


def _now_iso() -> str:
    """台北時區 ISO8601。獨立實作，避免 service 依賴 agents/isa 層。"""
    return datetime.now(_TAIPEI).isoformat()


def compute_evidence_fingerprint(raw_evidence: Optional[Sequence[Mapping[str, Any]]]) -> str:
    """把 A1/A2 的 raw_evidence 壓成單一指紋（SHA-256 十六進位）。

    特性：
    - **順序無關**：A1/A2 並行累加，evidence 順序不固定 → 先排序再雜湊，
      同一組證據不論順序得到相同指紋。
    - **以 sha256_hash 為主**：每筆 evidence 本身已帶原始資料的 sha256_hash；
      缺漏時退而用 (evidence_id, source_path, observation_time) 當穩定識別。
    - 空證據 → 回傳空字串（交給 evaluate 判為 UNVERIFIED 情境）。
    """
    if not raw_evidence:
        return ""

    keys: List[str] = []
    for ev in raw_evidence:
        if not isinstance(ev, dict):
            continue
        sha = ev.get("sha256_hash")
        if sha:
            keys.append(str(sha))
        else:
            # fallback：沒有原始 hash 時，用穩定欄位組出識別字串
            fallback = "|".join([
                str(ev.get("evidence_id", "")),
                str(ev.get("source_path", "")),
                str(ev.get("observation_time", "")),
            ])
            keys.append("FB:" + fallback)

    if not keys:
        return ""

    canonical = json.dumps(sorted(keys), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def evaluate_draft_freshness(state: Dict[str, Any]) -> Dict[str, Any]:
    """比對草稿蓋的指紋 vs 當前上游指紋，回報新鮮度。

    回傳 dict：
        status                 VERIFIED | STALE | UNVERIFIED
        upstream_evidence_hash 草稿被建立時蓋的指紋（None 表示沒蓋章）
        current_evidence_hash  目前 raw_evidence 的指紋
        evaluated_at           判斷時間 ISO8601
    """
    draft = state.get("draft_report")
    current = compute_evidence_fingerprint(state.get("raw_evidence") or [])

    stamped: Optional[str] = None
    if isinstance(draft, dict):
        stamped = draft.get("upstream_evidence_hash") or None

    if not isinstance(draft, dict) or not stamped:
        status = UNVERIFIED
    elif stamped == current:
        status = VERIFIED
    else:
        status = STALE

    return {
        "status": status,
        "upstream_evidence_hash": stamped,
        "current_evidence_hash": current,
        "evaluated_at": _now_iso(),
    }
