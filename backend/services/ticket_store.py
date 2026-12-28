"""
Exception Ticket Store — 異常 ticket 系統（TODO-B6）。

目的：
- 異常 ticket / case 系統
- 修復流程正式化（指派 → 補抓 / 重抓 → 修正 → 驗證 → 解除 gate）

設計選擇：
- **JSON file-based persistence**（與 dashboard/data/hitl-sessions 同模式）—
  不引入新 DB 依賴；後續可遷移至 sqlite/postgres
- **append-only fix_actions log**（修復過程的時間序）— 全程可溯，不刪除
- **5 階段 status flow**：open → in_progress → fixed → verified → closed
- **與 anomaly_taxonomy 對齊**：class_ 用 A/B/C/D 四大類分頭找人
- **多源觸發**：hard_gate / a6_reject / a6_changes_requested / a6_modified / agent_b_redo

非範圍：
- 通知系統（email / Slack） — 待 dashboard 整合（6 月）
- 跨 ticket 統計 — 由 KPI dashboard 後續加（D6 延伸）
- 自動指派 — 目前 reviewer 手動填入
"""
from __future__ import annotations

import json
import logging
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import Any, Iterable, Optional

# audit §3.9：TZ_TAIPEI / 時間工具改用集中模組
from backend.services import db
from backend.utils.atomic_io import atomic_write_text
from backend.utils.safe_path import env_path
from backend.utils.time_utils import TZ_TAIPEI

logger = logging.getLogger(__name__)


# ── 跨語言共用常數（audit §3.4）─────────────────────────────
# 與 dashboard/lib/ticketStore.js 共讀同一份 backend/config/shared_constants.json
# 修改規則：改 JSON → 兩端自動同步。**禁止只改一端**。
_SHARED_CONSTANTS_PATH = Path(__file__).resolve().parents[1] / "config" / "shared_constants.json"


def _load_shared_constants() -> dict:
    try:
        return json.loads(_SHARED_CONSTANTS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        logger.error("[ticket_store] shared_constants.json 讀取失敗，採 fallback：%s", e)
        # Fallback 與 JSON 同步；只在檔案損毀 / 不存在時生效
        return {
            "ticket": {
                "sla_hours": {"P1": 2.0, "P2": 8.0, "P3": 48.0, "P4": 168.0},
                "status_flow": {"rules": {}},
                "fix_action_types": ["assign", "refetch", "correct", "verify",
                                     "release_gate", "comment"],
            }
        }


_SHARED = _load_shared_constants()


def _now_iso() -> str:
    return datetime.now(TZ_TAIPEI).isoformat()


# ── SLA（B6 §9.6 — 改從 shared_constants.json 讀，audit §3.4）─────
# 各嚴重度的處理時限（小時）— 對應 docs/technical/operational_sop.md §4 部分降級
# 與 anomaly_taxonomy §4 P1-P4 行為定義。closed 之 ticket 不再計算 overdue。
SLA_HOURS: dict[str, float] = {
    k: float(v) for k, v in _SHARED["ticket"]["sla_hours"].items()
}


def compute_sla_due(severity: str, created_at_iso: str) -> Optional[str]:
    """依 severity 計算 SLA 到期時間（ISO 8601）。未知 severity 回 None。"""
    hours = SLA_HOURS.get(severity)
    if hours is None or not created_at_iso:
        return None
    try:
        created = datetime.fromisoformat(created_at_iso)
    except (ValueError, TypeError):
        return None
    return (created + timedelta(hours=hours)).isoformat()


def is_ticket_overdue(ticket: dict | Any, now: Optional[datetime] = None) -> bool:
    """ticket 是否逾期：

    - status 為 closed → 永不逾期（已結案）
    - 缺 created_at / 無 SLA 規則 → False
    - now > created_at + SLA_HOURS[severity] → True
    """
    if isinstance(ticket, dict):
        status = ticket.get("status")
        severity = ticket.get("severity", "")
        created_at = ticket.get("created_at", "")
    else:
        status = getattr(ticket, "status", None)
        severity = getattr(ticket, "severity", "")
        created_at = getattr(ticket, "created_at", "")

    if status == TicketStatus.CLOSED.value if False else status == "closed":  # avoid forward ref
        return False
    if not created_at:
        return False
    hours = SLA_HOURS.get(severity)
    if hours is None:
        return False
    try:
        created = datetime.fromisoformat(created_at)
    except (ValueError, TypeError):
        return False
    current = now or datetime.now(created.tzinfo or TZ_TAIPEI)
    return current > created + timedelta(hours=hours)


# ── Enums ─────────────────────────────────────────────────


class TicketSource(str, Enum):
    HARD_GATE = "hard_gate"            # Hard Gate 觸發
    A6_REJECT = "a6_reject"            # A6 reviewer 拒絕（舊決策，歷史保留）
    A6_CHANGES_REQUESTED = "a6_changes_requested"  # A6 退回修正 → 待訂正重產
    A6_MODIFY = "a6_modify"            # A6 reviewer 修改（記錄差異）
    AGENT_B_REDO = "agent_b_redo"      # Agent B 連續 redo 達上限
    MANUAL = "manual"                  # 人工建立（reviewer 主動發單）


class TicketStatus(str, Enum):
    OPEN = "open"                      # 已建單未指派
    IN_PROGRESS = "in_progress"        # 已指派處理中
    FIXED = "fixed"                    # 已修正待驗證
    VERIFIED = "verified"              # 已驗證可解 gate
    CLOSED = "closed"                  # 已解 gate 結案


class FixActionType(str, Enum):
    ASSIGN = "assign"                  # 指派處理人
    REFETCH = "refetch"                # 補抓 / 重抓資料
    CORRECT = "correct"                # 修正內容 / 規則
    VERIFY = "verify"                  # 驗證修正結果
    RELEASE_GATE = "release_gate"      # 解除 Hard Gate
    COMMENT = "comment"                # 一般說明 / 觀察紀錄


# ── Dataclasses ───────────────────────────────────────────


@dataclass
class FixAction:
    """ticket 上每一次操作的紀錄（append-only）。

    Args:
        action_type: FixActionType
        actor: 操作者 user_id（reviewer / admin / editor）
        description: 自由描述
        evidence_before: 改動前的關鍵內容（可選 — 例如 evidence id / draft snippet）
        evidence_after: 改動後（驗證 / 重抓後）
        timestamp: ISO8601 時間
    """
    action_type: str
    actor: str
    description: str
    timestamp: str = field(default_factory=_now_iso)
    evidence_before: Optional[str] = None
    evidence_after: Optional[str] = None


@dataclass
class Ticket:
    """單張 ticket — 對應一次需要追溯的異常事件。"""
    id: str
    source: str                        # TicketSource value
    status: str                        # TicketStatus value
    run_id: Optional[str]
    severity: str                      # P1/P2/P3/P4（從 ActiveError 來）
    class_: str                        # A/B/C/D（四大類）
    title: str                         # 一行摘要（自動或手動）
    description: str                   # 完整描述
    error_codes: list[str] = field(default_factory=list)   # ["E001","E007",...]
    evidence_ids: list[str] = field(default_factory=list)
    assignees: list[str] = field(default_factory=list)
    fix_actions: list[dict] = field(default_factory=list)  # FixAction 之 asdict（保證可序列化）
    created_at: str = field(default_factory=_now_iso)
    updated_at: str = field(default_factory=_now_iso)
    closed_at: Optional[str] = None


# ── Store ─────────────────────────────────────────────────


def _new_ticket_id() -> str:
    """格式：TKT-YYYYMMDD-XXXXXX（與 evidence_id / run_id 一致風格）。"""
    date_str = datetime.now(TZ_TAIPEI).strftime("%Y%m%d")
    suffix = uuid.uuid4().hex[:6].upper()
    return f"TKT-{date_str}-{suffix}"


class TicketStore:
    """JSON file-based ticket persistence。

    schema 為 list[Ticket-asdict]，整檔覆寫（小規模、低併發、開發優先）。
    """

    def __init__(self, store_path: Path, backend: str | None = None):
        self.store_path = Path(store_path)
        # backend: 'json'（預設）或 'sqlite'（EOC_STORE_BACKEND 控制；主線預設 json）
        self.backend = (backend or db.get_store_backend()).lower()
        if self.backend == "sqlite":
            with db.connect(self.store_path) as conn:
                db.init_tickets_schema(conn)
        else:
            self.store_path.parent.mkdir(parents=True, exist_ok=True)
            if not self.store_path.exists():
                self.store_path.write_text("[]", encoding="utf-8")

    # ── 內部 IO ──

    def _all_raw(self) -> list[dict]:
        """回傳所有 ticket dict（不論後端）—— 供 list/overdue 共用篩選邏輯。"""
        if self.backend == "sqlite":
            with db.connect(self.store_path) as conn:
                rows = conn.execute("SELECT payload FROM tickets").fetchall()
            return [json.loads(r["payload"]) for r in rows]
        return self._load()

    def _load(self) -> list[dict]:
        try:
            data = json.loads(self.store_path.read_text(encoding="utf-8"))
            if not isinstance(data, list):
                logger.warning("[ticket_store] 檔案非 list，視為空檔重建")
                return []
            return data
        except (json.JSONDecodeError, OSError) as e:
            logger.error("[ticket_store] 讀取失敗：%s — 視為空檔", e)
            return []

    def _save(self, tickets: list[dict]) -> None:
        atomic_write_text(
            self.store_path,
            json.dumps(tickets, ensure_ascii=False, indent=2),
        )

    # ── 主 API ──

    def create(
        self,
        *,
        source: TicketSource | str,
        severity: str,
        class_: str,
        title: str,
        description: str,
        run_id: Optional[str] = None,
        error_codes: Optional[Iterable[str]] = None,
        evidence_ids: Optional[Iterable[str]] = None,
        assignees: Optional[Iterable[str]] = None,
        notify: bool = True,
    ) -> Ticket:
        """建立 ticket。

        Args:
            notify: True 時自動呼叫 notifier（env 控制 channel 開關）；
                False 時跳過（測試 / 大量 import 等情境）
        """
        ticket = Ticket(
            id=_new_ticket_id(),
            source=source.value if isinstance(source, TicketSource) else str(source),
            status=TicketStatus.OPEN.value,
            run_id=run_id,
            severity=severity,
            class_=class_,
            title=title,
            description=description,
            error_codes=list(error_codes or []),
            evidence_ids=list(evidence_ids or []),
            assignees=list(assignees or []),
        )
        if self.backend == "sqlite":
            d = asdict(ticket)
            with db.connect(self.store_path) as conn, db.write_txn(conn):
                conn.execute(
                    "INSERT INTO tickets "
                    "(id,status,severity,class_,source,run_id,created_at,updated_at,payload)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    (d["id"], d["status"], d["severity"], d["class_"], d["source"],
                     d["run_id"], d["created_at"], d["updated_at"],
                     json.dumps(d, ensure_ascii=False)),
                )
        else:
            all_tickets = self._load()
            all_tickets.append(asdict(ticket))
            self._save(all_tickets)
        logger.info("[ticket_store] 建單 %s source=%s class=%s severity=%s",
                    ticket.id, ticket.source, class_, severity)

        if notify:
            try:
                from backend.services.notifier import send_ticket_notification
                send_ticket_notification(asdict(ticket))
            except Exception as e:
                logger.warning("[ticket_store] notifier 觸發失敗（吞掉）：%s", e)

        return ticket

    def get(self, ticket_id: str) -> Optional[Ticket]:
        if self.backend == "sqlite":
            with db.connect(self.store_path) as conn:
                row = conn.execute(
                    "SELECT payload FROM tickets WHERE id=?", (ticket_id,)
                ).fetchone()
            return Ticket(**json.loads(row["payload"])) if row else None
        for raw in self._load():
            if raw.get("id") == ticket_id:
                return Ticket(**raw)
        return None

    def list_overdue(self) -> list[Ticket]:
        """所有 status != closed 且 now > created_at + SLA(severity) 的 ticket。"""
        return [Ticket(**raw) for raw in self._all_raw() if is_ticket_overdue(raw)]

    def list_tickets(
        self,
        *,
        status: Optional[TicketStatus | str] = None,
        source: Optional[TicketSource | str] = None,
        run_id: Optional[str] = None,
        class_: Optional[str] = None,
    ) -> list[Ticket]:
        """依條件篩選 tickets；多條件為 AND。"""
        results: list[Ticket] = []
        sval = (status.value if isinstance(status, TicketStatus) else status) if status else None
        srcval = (source.value if isinstance(source, TicketSource) else source) if source else None
        for raw in self._all_raw():
            if sval and raw.get("status") != sval:
                continue
            if srcval and raw.get("source") != srcval:
                continue
            if run_id and raw.get("run_id") != run_id:
                continue
            if class_ and raw.get("class_") != class_:
                continue
            results.append(Ticket(**raw))
        return results

    def add_action(
        self,
        ticket_id: str,
        action: FixAction,
    ) -> Optional[Ticket]:
        """append 一筆 FixAction，並推進 status。"""
        if self.backend == "sqlite":
            # 單筆 row + BEGIN IMMEDIATE：並行的同 ticket read-modify-write 被序列化（不丟更新）
            with db.connect(self.store_path) as conn, db.write_txn(conn):
                row = conn.execute(
                    "SELECT payload FROM tickets WHERE id=?", (ticket_id,)
                ).fetchone()
                if not row:
                    logger.warning("[ticket_store] 找不到 ticket %s", ticket_id)
                    return None
                raw = json.loads(row["payload"])
                raw.setdefault("fix_actions", []).append(asdict(action))
                raw["updated_at"] = _now_iso()
                raw["status"] = _next_status(raw.get("status"), action.action_type)
                if raw["status"] == TicketStatus.CLOSED.value:
                    raw["closed_at"] = _now_iso()
                conn.execute(
                    "UPDATE tickets SET status=?, updated_at=?, payload=? WHERE id=?",
                    (raw["status"], raw["updated_at"],
                     json.dumps(raw, ensure_ascii=False), ticket_id),
                )
                return Ticket(**raw)
        all_tickets = self._load()
        for idx, raw in enumerate(all_tickets):
            if raw.get("id") != ticket_id:
                continue
            raw.setdefault("fix_actions", []).append(asdict(action))
            raw["updated_at"] = _now_iso()
            # 自動推進 status
            raw["status"] = _next_status(raw.get("status"), action.action_type)
            if raw["status"] == TicketStatus.CLOSED.value:
                raw["closed_at"] = _now_iso()
            all_tickets[idx] = raw
            self._save(all_tickets)
            return Ticket(**raw)
        logger.warning("[ticket_store] 找不到 ticket %s", ticket_id)
        return None

    def transition(
        self,
        ticket_id: str,
        new_status: TicketStatus | str,
        actor: str,
        reason: str = "",
    ) -> Optional[Ticket]:
        """直接設定 status（不經 add_action 推進）；同時記一筆 comment 動作。"""
        sval = new_status.value if isinstance(new_status, TicketStatus) else str(new_status)
        if sval not in {s.value for s in TicketStatus}:
            raise ValueError(f"未知 status: {sval}")
        comment = asdict(FixAction(
            action_type=FixActionType.COMMENT.value,
            actor=actor,
            description=f"狀態變更為 {sval}：{reason}",
        ))
        if self.backend == "sqlite":
            with db.connect(self.store_path) as conn, db.write_txn(conn):
                row = conn.execute(
                    "SELECT payload FROM tickets WHERE id=?", (ticket_id,)
                ).fetchone()
                if not row:
                    return None
                raw = json.loads(row["payload"])
                raw["status"] = sval
                raw["updated_at"] = _now_iso()
                if sval == TicketStatus.CLOSED.value:
                    raw["closed_at"] = _now_iso()
                raw.setdefault("fix_actions", []).append(comment)
                conn.execute(
                    "UPDATE tickets SET status=?, updated_at=?, payload=? WHERE id=?",
                    (raw["status"], raw["updated_at"],
                     json.dumps(raw, ensure_ascii=False), ticket_id),
                )
                return Ticket(**raw)
        all_tickets = self._load()
        for idx, raw in enumerate(all_tickets):
            if raw.get("id") != ticket_id:
                continue
            raw["status"] = sval
            raw["updated_at"] = _now_iso()
            if sval == TicketStatus.CLOSED.value:
                raw["closed_at"] = _now_iso()
            raw.setdefault("fix_actions", []).append(comment)
            all_tickets[idx] = raw
            self._save(all_tickets)
            return Ticket(**raw)
        return None


# ── status 推進規則 ───────────────────────────────────────


# 從 shared_constants.json 載入；改 JSON 兩端同步生效（audit §3.4）
_STATUS_RULES: dict[str, dict[str, str]] = _SHARED["ticket"]["status_flow"]["rules"]


def _next_status(current: str, action_type: str) -> str:
    """依當前 status + action_type 推進到下一個 status；無對應規則時保持不變。"""
    return _STATUS_RULES.get(current or "", {}).get(action_type, current or TicketStatus.OPEN.value)


# ── 預設 singleton ────────────────────────────────────────


# 以 repo 根錨定絕對路徑（parents[2] = repo root），避免被「執行時 cwd」影響：
# dashboard 透過 spawn 啟動 python 時 cwd=dashboard/，若用相對路徑會寫到
# dashboard/dashboard/data/tickets.json，導致 dashboard 讀不到（path doubling bug）。
# pytest（cwd=repo root）解析結果與原本相同，行為不變。
_DEFAULT_STORE_PATH = Path(__file__).resolve().parents[2] / "dashboard" / "data" / "tickets.json"
_default_store: Optional[TicketStore] = None


def _configured_store_path() -> Path:
    """`TICKET_STORE_PATH`（**只認絕對路徑**）> repo 錨定的預設路徑。

    為什麼要讀這個環境變數：Python 端原本完全沒有可設定的路徑，於是**所有**
    碰到自動建單的測試都寫進開發機真正的 `dashboard/data/tickets.json`
    （2026-09-16 實查：296 筆裡幾乎全是測試 run_id）。這與階段 8 在
    `tests/conftest.py` 堵掉的那類漏洞是同一族——慣例靠人記得，護欄靠程式擋。

    為什麼只認絕對路徑：`dashboard/lib/ticketStore.js` 讀同一個變數，但相對路徑
    是以它的 `process.cwd()`（＝`dashboard/`）解析的。兩端對相對路徑的解讀不同
    ＝兩個不同的工單檔，而且沒有任何錯誤訊息。寧可忽略並警告，也不要分岔。
    """
    path = env_path("TICKET_STORE_PATH")  # 值須通過 safe_path 的字元白名單
    if path is None:
        return _DEFAULT_STORE_PATH
    if not path.is_absolute():
        logger.warning(
            "[ticket_store] TICKET_STORE_PATH 是相對路徑，Python 端忽略並沿用 %s"
            "（dashboard 端以 dashboard/ 為基準解析，兩端會指到不同檔案）",
            _DEFAULT_STORE_PATH,
        )
        return _DEFAULT_STORE_PATH
    return path


#: `reset_default_store(path)` 明確指定的路徑。**它必須贏過環境變數**——
#: 呼叫端都明講「我要用這個檔」了，再被 env 蓋掉就等於這個參數沒有用。
#: 實際踩到：`tests/conftest.py` 為了隔離把 `TICKET_STORE_PATH` 指到 sandbox tmp 後，
#: `test_a6_ticket_hook.py` 的 `reset_default_store(tmp_path / "tickets.json")` 被無聲
#: 覆蓋——自動建單寫進 env 那個檔、測試卻去讀自己指定的那個，斷言變成「0 張工單」。
_explicit_store_path: Optional[Path] = None


def get_default_store() -> TicketStore:
    global _default_store
    configured = _explicit_store_path or _configured_store_path()
    # 路徑變了就重建 singleton：pytest 的 monkeypatch.setenv 是逐測試設定的，
    # 若快取住第一個測試看到的路徑，後面的測試會全部寫到別人的 tmp 目錄去。
    if _default_store is None or _default_store.store_path != configured:
        _default_store = TicketStore(configured)
    return _default_store


def reset_default_store(path: Optional[Path] = None) -> TicketStore:
    """測試用：重置 singleton 並可指定新路徑。

    傳 `path` ＝ 明確指定，之後 `get_default_store()` 一律用它（env 不再介入），
    直到不帶參數再呼叫一次清掉為止。
    """
    global _default_store, _explicit_store_path
    if path:
        _explicit_store_path = Path(path)
        _default_store = TicketStore(_explicit_store_path)
    else:
        _explicit_store_path = None
        _default_store = None
    return _default_store if _default_store else get_default_store()


# ── 自動建單輔助 ──────────────────────────────────────────


def create_ticket_from_hard_gate(
    *,
    run_id: str,
    active_errors: list[dict],
    store: Optional[TicketStore] = None,
) -> Optional[Ticket]:
    """Hard Gate 觸發時的自動建單。

    依**最高嚴重度**的 unresolved error 開單，error_codes 收齊全部 unresolved。
    """
    store = store or get_default_store()
    unresolved = [e for e in active_errors if not e.get("resolved")]
    if not unresolved:
        return None
    top = max(unresolved, key=lambda e: _severity_rank(e.get("severity", "P4")))
    codes = sorted({e.get("code", "") for e in unresolved if e.get("code")})
    title = f"Hard Gate {top.get('severity')}/{top.get('class_')} — {top.get('code')}"
    description_lines = [f"- [{e.get('code')}] {e.get('severity')}/{e.get('class_')}: "
                         f"{e.get('description', '')}" for e in unresolved]
    return store.create(
        source=TicketSource.HARD_GATE,
        severity=top.get("severity", "P2"),
        class_=top.get("class_", "C"),
        title=title,
        description="\n".join(description_lines),
        run_id=run_id,
        error_codes=codes,
    )


def create_ticket_from_a6_reject(
    *,
    run_id: str,
    reviewer_id: str = "",
    reason: str = "",
    store: Optional[TicketStore] = None,
) -> Ticket:
    """A6 reviewer reject 時的自動建單。"""
    store = store or get_default_store()
    return store.create(
        source=TicketSource.A6_REJECT,
        severity="P2",                # reject 預設 P2（需人工處理）
        class_="D",                   # D 輸出（草稿被退）
        title=f"A6 拒絕草稿 — run_id={run_id}",
        description=f"reviewer={reviewer_id or 'unknown'}; reason={reason or '（未填）'}",
        run_id=run_id,
        assignees=[reviewer_id] if reviewer_id else [],
    )


def create_ticket_from_a6_changes_requested(
    *,
    run_id: str,
    reviewer_id: str = "",
    reason: str = "",
    operation_id: str = "",
    store: Optional[TicketStore] = None,
) -> Ticket:
    """A6「退回修正」的自動建單——**待訂正重產**（需求 2，2026-09-16）。

    為什麼不沿用 `create_ticket_from_a6_reject`：那張單的標題是「A6 拒絕草稿」、
    理由固定落「（未填）」（呼叫端從來沒把理由傳進來）。承辦人在工單系統裡看到的
    是「某一報被拒絕了、沒說為什麼」，而實際要做的事是**回源頭把資料訂正、
    重新產一報**。標題與理由都得說出這件事，不然工單等於沒開。

    舊的 `a6_reject` 來源與既有工單原樣保留（歷史事實不改寫）。
    """
    store = store or get_default_store()
    lines = [
        "承辦人退回修正，需回資料來源訂正後**重新產製一報**（本報不發布）。",
        f"reviewer={reviewer_id or 'unknown'}",
        f"reason={reason or '（未填）'}",
        f"original_run_id={run_id or '（未提供）'}",
        f"operation_id={operation_id or '（未提供）'}",
    ]
    return store.create(
        source=TicketSource.A6_CHANGES_REQUESTED,
        severity="P2",                # 與 reject 同級：有人得動手處理
        class_="D",                   # D 輸出（草稿被退）
        title=f"待訂正重產 — run_id={run_id}",
        description="\n".join(lines),
        run_id=run_id,
        assignees=[reviewer_id] if reviewer_id else [],
    )


def create_ticket_from_a6_modify(
    *,
    run_id: str,
    reviewer_id: str = "",
    diff_summary: str = "",
    store: Optional[TicketStore] = None,
) -> Ticket:
    """A6 reviewer modify 時的自動建單（紀錄修改）。"""
    store = store or get_default_store()
    return store.create(
        source=TicketSource.A6_MODIFY,
        severity="P3",                # modify 為 P3（不阻擋但要記）
        class_="D",
        title=f"A6 人工修改草稿 — run_id={run_id}",
        description=f"reviewer={reviewer_id or 'unknown'}; diff={diff_summary or '（未提供）'}",
        run_id=run_id,
        assignees=[reviewer_id] if reviewer_id else [],
    )


def create_ticket_from_agent_b_redo_exhausted(
    *,
    run_id: str,
    retry_count: int,
    last_score: Optional[dict] = None,
    store: Optional[TicketStore] = None,
) -> Ticket:
    """Agent B 連續 redo 達上限時的自動建單。"""
    store = store or get_default_store()
    score_str = json.dumps(last_score, ensure_ascii=False) if last_score else "（無）"
    return store.create(
        source=TicketSource.AGENT_B_REDO,
        severity="P2",
        class_="C",                   # C 流程（推論失敗）
        title=f"Agent B redo 達上限 ({retry_count} 次)",
        description=f"run_id={run_id}; 最後一次 scorecard={score_str}",
        run_id=run_id,
    )


_SEVERITY_RANK = {"P1": 4, "P2": 3, "P3": 2, "P4": 1}


def _severity_rank(severity: str) -> int:
    return _SEVERITY_RANK.get(severity, 0)
