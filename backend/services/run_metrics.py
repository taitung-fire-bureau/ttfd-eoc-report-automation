"""成效量測紀錄器（階段 8）——每次正式 workflow 留下可量測的一列。

## 為什麼需要這一層

階段 1–7 補的都是「產報正確性」與「人工核可鏈」。到階段 7 結束為止，**沒有任何一層
在量測系統自己的表現**：

- `run_steps.duration_ms` 從建表就存在，全專案零個呼叫端寫過它——「各 Agent 耗時」
  查不到。
- 承辦人實際在用的路徑乙（`backend/scripts/run_pipeline.py`）連 `reports` 那一列都
  不寫，而且僅有的帳本寫入全鎖在預設 `off` 的 `EOC_RUN_LEDGER` 後面。
- 人工審核的開始／結束、退回次數、修改欄位數散在兩個 JSON 檔，沒有彙總。

本模組是那個缺掉的量測層。

## 兩個刻意的設計決定

**一、無條件寫入，旗標預設開。** 用自己的 `EOC_RUN_METRICS`（預設 `on`），
**不沿用 `EOC_RUN_LEDGER`（預設 off）的慣例**。理由：階段 8 的要求是「每次正式
workflow 至少記錄」，掛在預設關閉的旗標後面會讓這句話變成假的。比照
`draft_manifest` 與 `validate_numeric_report` 的既有無條件寫入。
寫入失敗一律 `logger.error` **並且不阻擋產報**——量測壞掉不該讓災害應變報告產不出來，
但也絕不靜默（靜默降級正是本專案一再踩到的坑）。

**二、不建第二套 trace。** `run_steps` 維持原樣（旗標控制的 LangGraph 節點軌跡，
在路徑乙根本不會產生）；本模組是**一報一列的成效彙總**，逐 agent 耗時以 JSON 存在
同一列。兩者資料有重疊是刻意的，不是重複實作——比照 `_audit_rule_block` 與
`run_alarms` 已經並存的那組理由。

## 統計口徑寫在 schema 裡，不靠事後推

`run_id` 是主鍵，同 run_id 重跑只會 `attempt_no += 1`，**不新增列**——所以「重試被
數成第二次產報」在資料層就不可能發生。三種 run_kind（實戰／演練／回溯）是必填欄位，
判不出來一律 `unknown` 自成一桶，**絕不併進 live**。
"""
from __future__ import annotations

import difflib
import json
import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

from backend.services import db
from backend.services.runtime_persistence import iso_now

logger = logging.getLogger(__name__)

ENV_FLAG = "EOC_RUN_METRICS"

# ── run_kind：三種產報要分開統計，判不出來的自成一桶 ──────────────
RUN_KIND_LIVE = "live"        # 正式實戰
RUN_KIND_DRILL = "drill"      # 模擬演練（模擬資料）
RUN_KIND_REPLAY = "replay"    # 歷史回溯（看板 DB 重放）
RUN_KIND_UNKNOWN = "unknown"  # 判不出來——獨立呈現，不得併進 live
RUN_KINDS = (RUN_KIND_LIVE, RUN_KIND_DRILL, RUN_KIND_REPLAY, RUN_KIND_UNKNOWN)

#: 首頁資料來源標籤 → run_kind。前端 `index.js` 一直有把 `source: activeSource`
#: （`'real'` / `'mock'`）送進 `/api/run-pipeline`，只是 Python 端一直沒用它。
_SOURCE_TO_RUN_KIND = {
    "real": RUN_KIND_LIVE,
    "live": RUN_KIND_LIVE,
    "mock": RUN_KIND_DRILL,
    "drill": RUN_KIND_DRILL,
    "replay": RUN_KIND_REPLAY,
    "board_replay": RUN_KIND_REPLAY,
}

# ── fallback 的明確定義（沿用 report_store._extract_alarms 的 E012／E011 分界）──
#
# 三者**不合併**。「已自動切到備援、報告照樣出得來」與「備援也過期了、只能轉人工」
# 與「主備皆無、什麼都沒有」是三種完全不同的營運事件；合併統計會讓
# 「備援成功率」這種對外數字失去意義。
FALLBACK_TRIGGERED_STATUSES = frozenset({"fallback_used"})          # E012 / P3
FALLBACK_STALE_STATUSES = frozenset({"fallback_stale"})             # E011 / P2
FALLBACK_UNAVAILABLE_STATUSES = frozenset({"no_source_available"})  # E011 / P2


def metrics_enabled() -> bool:
    """是否記錄成效量測。預設 **on**（見模組說明）；`EOC_RUN_METRICS=off` 可停。"""
    return (os.getenv(ENV_FLAG) or "on").strip().lower() in {"on", "1", "true", "yes"}


# ── 純函式：分類與計數（無 I/O，供統計測試直接打）───────────────

def classify_run_kind(
    *,
    run_kind: Optional[str] = None,
    source: Optional[str] = None,
) -> str:
    """決定這次產報屬於哪一種。**唯一的判定處**，不要在呼叫端各自推。

    優先序：呼叫端明確指定的 `run_kind` > 資料來源標籤 `source` > `unknown`。
    任何無法對應的值一律回 `unknown`，**不猜、不預設成 live**——把判不出來的跑次
    算進「正式實戰」，對外就會變成灌水的實戰次數。
    """
    for candidate in (run_kind, source):
        if not isinstance(candidate, str):
            continue
        normalized = candidate.strip().lower()
        if normalized in RUN_KINDS:
            return normalized
        mapped = _SOURCE_TO_RUN_KIND.get(normalized)
        if mapped:
            return mapped
    return RUN_KIND_UNKNOWN


def classify_degradations(degradations: Optional[Sequence[dict]]) -> dict:
    """把 `state["source_degradations"]` 分成三個明確的桶 + 一個「沒認出來」的桶。

    回傳 `{triggered, stale, unavailable, unclassified, sources}`。

    `unclassified` 的存在是刻意的：未來若新增了降級狀態而忘了更新這裡，它會出現在
    manifest 上，而不是被安靜地吃掉變成「沒有 fallback」。
    """
    triggered = stale = unavailable = 0
    unclassified: list[str] = []
    sources: list[dict] = []
    for item in degradations or []:
        if not isinstance(item, dict):
            continue
        status = item.get("status")
        if status in FALLBACK_TRIGGERED_STATUSES:
            triggered += 1
            bucket = "triggered"
        elif status in FALLBACK_STALE_STATUSES:
            stale += 1
            bucket = "stale"
        elif status in FALLBACK_UNAVAILABLE_STATUSES:
            unavailable += 1
            bucket = "unavailable"
        else:
            unclassified.append(str(status))
            bucket = "unclassified"
        sources.append(
            {
                "item": item.get("item"),
                "status": status,
                "bucket": bucket,
                "sourceSystem": item.get("source_system"),
                "reason": item.get("reason") or item.get("fallback_reason"),
                "observationTime": item.get("observation_time"),
            }
        )
    return {
        "triggered": triggered,
        "stale": stale,
        "unavailable": unavailable,
        "unclassified": unclassified,
        "sources": sources,
    }


def _positional_numeric_fields(text: str) -> dict[tuple, Optional[float]]:
    """把文字裡的數字排成「(章, 節, 該節第幾個數字) → 值」。

    用**位置**當鍵而不是用值本身，才答得出「改了幾個欄位」：把「淹水 12 處」改成
    「淹水 15 處」是同一個位置換了值＝**1 個欄位**。先前以值的對稱差集計數會得到 2
    （12 消失、15 出現），量的其實是編輯操作數（階段 8 code review H-03）。

    ⚠ 已知限制：在中間**插入**一個新數字會讓其後所有序位平移，計數因此偏高。
    要根治得靠穩定的欄位座標（`value_provenance` 的 `canonical_key`），
    那要等草稿與修改稿都有 provenance 才做得到；在那之前這個限制照實寫在這裡。
    """
    from backend.services.value_provenance import extract_numeric_tokens

    fields: dict[tuple, Optional[float]] = {}
    counters: dict[tuple, int] = {}
    for token in extract_numeric_tokens(text):
        section = (token.get("chapter"), token.get("section"))
        index = counters.get(section, 0)
        counters[section] = index + 1
        fields[(*section, index)] = token.get("value")
    return fields


def count_modified_fields(
    original: Optional[str], modified: Optional[str]
) -> tuple[Optional[int], str]:
    """承辦人改了幾個「欄位」，以及**用哪一種算法算的**。

    `modified` 決策自階段 5 起已被禁止（人工改字會讓數值的來源座標失效），所以正常
    流程下這個數字必為 0。定義仍然要存在且誠實：未來政策若放寬，數字必須有意義。

    做法：把兩份內容各抽一次數值 token（沿用 `value_provenance.extract_numeric_tokens`，
    不另寫一套斷詞），以**位置**（章、節、該節第幾個數字）配對，值不同才算一個欄位。
    抽不到任何數值時退回行層級的編輯操作數。

    **回傳的第二個值是算法名稱，不是裝飾。** 少了它，「量不到」與「真的是 0」
    在報表上長得一模一樣——那正是本專案一路在消除的失敗模式。三種算法：

    - `identical`：兩份內容一模一樣。
    - `numeric_field_positional`：位置配對的數值欄位數（見 `_positional_numeric_fields`）。
    - `changed_line_operations`：抽不到數值時的退路。名稱刻意寫明是**操作數**
      （刪一行＋增一行算 2），不是欄位數——不得拿它冒充欄位數對外報告。
    """
    original = original or ""
    modified = modified or ""
    if original == modified:
        return 0, "identical"

    try:
        before = _positional_numeric_fields(original)
        after = _positional_numeric_fields(modified)
        if before or after:
            changed = sum(
                1 for key in set(before) | set(after)
                if before.get(key) != after.get(key)
            )
            return changed, "numeric_field_positional"
    except Exception as exc:  # noqa: BLE001 — 抽詞失敗就退回行數，但要說是退回的
        logger.error("[RunMetrics] 數值欄位比對失敗，退回行層級操作數：%s", exc)

    changed_lines = sum(
        1
        for line in difflib.unified_diff(
            original.splitlines(), modified.splitlines(), lineterm=""
        )
        if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))
    )
    return changed_lines, "changed_line_operations"


def duration_ms(started_at: Optional[str], ended_at: Optional[str]) -> Optional[int]:
    """兩個 ISO 時戳的毫秒差。任一端缺席或解析不了 → `None`，**不是 0**。"""
    if not started_at or not ended_at:
        return None
    try:
        start = datetime.fromisoformat(started_at)
        end = datetime.fromisoformat(ended_at)
    except (TypeError, ValueError):
        return None
    if start.tzinfo is None or end.tzinfo is None:
        start = start.replace(tzinfo=None)
        end = end.replace(tzinfo=None)
    return int((end - start).total_seconds() * 1000)


# ── 持久層 ──────────────────────────────────────────────────────

#: 量測寫入拿不到寫鎖時等多久。**刻意遠短於 `db.connect` 的 5 秒預設**：
#: 盡力而為的觀測資料不該讓正式產報等它。階段 8 code review M-04 實測——鎖被別人
#: 持有時 `start_run` 白等 5.54 秒才放棄，一次產報數次寫入就是十幾秒，
#: 量測反而拖慢了它在量的東西。等不到就放棄並記 error（不靜默）。
METRICS_BUSY_TIMEOUT_MS = 750


def _resolve_path(db_path: str | Path | None) -> Path:
    return Path(db_path) if db_path is not None else db.get_db_path()


def _connect(db_path: str | Path | None):
    return db.connect(_resolve_path(db_path), busy_timeout_ms=METRICS_BUSY_TIMEOUT_MS)


def _dumps(value: Any) -> Optional[str]:
    return None if value is None else json.dumps(value, ensure_ascii=False, default=str)


def _loads(value: Any, fallback: Any) -> Any:
    if not value:
        return fallback
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return fallback


def _guarded(action: str, fn, *args, **kwargs) -> bool:
    """跑一次寫入；失敗記 `logger.error` 回 False。**永遠不往上拋。**

    量測壞掉不可以讓災害應變報告產不出來；但也不可以安靜——所以是 error 不是 warning。
    """
    if not metrics_enabled():
        return False
    try:
        fn(*args, **kwargs)
        return True
    except Exception as exc:  # noqa: BLE001 — 量測失效不得阻擋產報
        logger.error("[RunMetrics] %s 失敗（不阻擋產報，但本次量測缺漏）：%s", action, exc)
        return False


def _ensure_schema(conn) -> None:
    db.init_run_metrics_schema(conn)


def _do_start_run(
    run_id: str,
    *,
    run_kind: str,
    trigger_type: Optional[str],
    event: Optional[str],
    report_seq: Optional[int],
    retry_of_run_id: Optional[str],
    collection_started_at: Optional[str],
    db_path: str | Path | None,
) -> None:
    if not run_id:
        raise ValueError("run_id is required")
    now = iso_now()
    started = collection_started_at or now
    with _connect(db_path) as conn:
        _ensure_schema(conn)
        with db.write_txn(conn):
            conn.execute(
                """
                INSERT INTO run_metrics (
                    run_id, run_kind, trigger_type, event, report_seq,
                    attempt_no, retry_of_run_id, collection_started_at,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    -- 同一個 run_id 再跑一次是**重試**，不是第二次產報：
                    -- 只把嘗試次數加一，絕不新增列。
                    attempt_no            = run_metrics.attempt_no + 1,
                    run_kind              = excluded.run_kind,
                    trigger_type          = COALESCE(excluded.trigger_type, run_metrics.trigger_type),
                    event                 = COALESCE(excluded.event, run_metrics.event),
                    report_seq            = COALESCE(excluded.report_seq, run_metrics.report_seq),
                    retry_of_run_id       = COALESCE(excluded.retry_of_run_id, run_metrics.retry_of_run_id),
                    collection_started_at = excluded.collection_started_at,
                    updated_at            = excluded.updated_at,
                    -- **這一輪還沒跑完，上一輪的成果一律清掉**（階段 8 code review H-02）。
                    -- 少了這段，重試剛開始或中途炸掉時，這一列會是「attempt_no=2、
                    -- 新的開始時間」卻仍掛著上一輪的 `stopped_at=complete` 與 60 秒耗時
                    -- ——看起來像一次成功的產報，實際上那是別次的結果。
                    -- 只清「這一次嘗試」的欄位；審核相關欄位屬於這一報而非這一次嘗試，
                    -- 不在此列。
                    draft_completed_at   = NULL,
                    draft_duration_ms    = NULL,
                    run_ended_at         = NULL,
                    attempt_status       = NULL,
                    stopped_at           = NULL,
                    agent_durations      = NULL,
                    fallback_triggered   = 0,
                    fallback_stale       = 0,
                    fallback_unavailable = 0,
                    fallback_sources     = NULL,
                    rule_block_count     = 0,
                    rule_blocks          = NULL,
                    ai_hint_count        = 0,
                    ai_hints             = NULL
                """,
                (
                    run_id, run_kind, trigger_type, event, report_seq,
                    retry_of_run_id, started, now, now,
                ),
            )


def start_run(
    run_id: str,
    *,
    run_kind: str = RUN_KIND_UNKNOWN,
    trigger_type: Optional[str] = None,
    event: Optional[str] = None,
    report_seq: Optional[int] = None,
    retry_of_run_id: Optional[str] = None,
    collection_started_at: Optional[str] = None,
    db_path: str | Path | None = None,
) -> bool:
    """開始一次產報：記下資料蒐集開始時間與這次的分類。"""
    return _guarded(
        "start_run", _do_start_run, run_id,
        run_kind=run_kind, trigger_type=trigger_type, event=event,
        report_seq=report_seq, retry_of_run_id=retry_of_run_id,
        collection_started_at=collection_started_at, db_path=db_path,
    )


def _do_ensure_run(
    run_id: str,
    *,
    run_kind: str,
    trigger_type: Optional[str],
    event: Optional[str],
    report_seq: Optional[int],
    db_path: str | Path | None,
) -> None:
    if not run_id:
        raise ValueError("run_id is required")
    now = iso_now()
    with _connect(db_path) as conn:
        _ensure_schema(conn)
        with db.write_txn(conn):
            conn.execute(
                """
                INSERT INTO run_metrics (
                    run_id, run_kind, trigger_type, event, report_seq,
                    attempt_no, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 1, ?, ?)
                ON CONFLICT(run_id) DO NOTHING
                """,
                (run_id, run_kind, trigger_type, event, report_seq, now, now),
            )


def ensure_run(
    run_id: str,
    *,
    run_kind: str = RUN_KIND_UNKNOWN,
    trigger_type: Optional[str] = None,
    event: Optional[str] = None,
    report_seq: Optional[int] = None,
    db_path: str | Path | None = None,
) -> bool:
    """確保這一報有一列可以往上寫，**且不動 `attempt_no`**。

    人工審核由路徑甲（`workflow_runtime`）開始，產報卻是路徑乙（`run_pipeline`）跑的，
    兩者共用同一個 `run_id`。審核端若呼叫 `start_run`，會把「開始審核」誤記成
    「第二次嘗試產報」——這正是要求 1 要防的那種假重試。所以審核端用這個。
    """
    return _guarded(
        "ensure_run", _do_ensure_run, run_id,
        run_kind=run_kind, trigger_type=trigger_type, event=event,
        report_seq=report_seq, db_path=db_path,
    )


def _do_update(run_id: str, fields: dict, db_path: str | Path | None) -> None:
    if not run_id:
        raise ValueError("run_id is required")
    if not fields:
        return
    fields = {**fields, "updated_at": iso_now()}
    assignments = ", ".join(f"{name} = ?" for name in fields)
    with _connect(db_path) as conn:
        _ensure_schema(conn)
        with db.write_txn(conn):
            cursor = conn.execute(
                f"UPDATE run_metrics SET {assignments} WHERE run_id = ?",
                (*fields.values(), run_id),
            )
            if cursor.rowcount == 0:
                # 沒有對應的列＝這一報的 start_run 沒跑到（或跑失敗了）。硬塞一列
                # 會產生一筆 run_kind 不明、時間點殘缺的假紀錄；讓它明確失敗，
                # 由 `_guarded` 記 error，比留下半真半假的量測誠實。
                raise LookupError(f"run_metrics row not found: {run_id}")


def record_agents(
    run_id: str,
    agents: Sequence[dict],
    *,
    db_path: str | Path | None = None,
) -> bool:
    """寫入逐 agent 耗時。`agents` 每筆需含 `agent` 與 `duration_ms`。"""
    normalized = [
        {
            "agent": item.get("agent"),
            "startedAt": item.get("started_at") or item.get("startedAt"),
            "endedAt": item.get("ended_at") or item.get("endedAt"),
            "durationMs": item.get("duration_ms")
            if item.get("duration_ms") is not None
            else item.get("durationMs"),
            "status": item.get("status"),
        }
        for item in agents or []
        if isinstance(item, dict)
    ]
    return _guarded(
        "record_agents", _do_update, run_id,
        {"agent_durations": _dumps(normalized)}, db_path,
    )


#: 這一次嘗試的結局。與 `stopped_at`（停在哪一關）是兩個不同的問題：
#: 一個問「跑完了沒」，一個問「停在哪」。
ATTEMPT_COMPLETE = "complete"   # 草稿真的產出來了
ATTEMPT_STOPPED = "stopped"     # 被規則擋下／沒產出草稿，但流程自己收尾了
ATTEMPT_ERROR = "error"         # 中途拋例外


def finish_draft(
    run_id: str,
    *,
    draft_available: bool = True,
    draft_completed_at: Optional[str] = None,
    collection_started_at: Optional[str] = None,
    stopped_at: Optional[str] = None,
    attempt_status: str = ATTEMPT_COMPLETE,
    degradations: Optional[Sequence[dict]] = None,
    rule_blocks: Optional[Sequence[dict]] = None,
    ai_hints: Optional[Sequence[dict]] = None,
    agents: Optional[Sequence[dict]] = None,
    db_path: str | Path | None = None,
) -> bool:
    """這一次嘗試結束：時間、fallback、固定規則攔截、AI 品質提示一次落定。

    `stopped_at` 記的是流程實際停在哪一關（`complete` / `format_gate` / `a5`…），
    與 `run_pipeline` 回給前端的 `stoppedAt` 同一個值。

    **`draft_available=False` 時不寫 `draft_completed_at` 與 `draft_duration_ms`。**
    Format Gate 擋下來、根本沒有草稿的那一次，如果照樣填「草稿完成時間」，
    它就會混進「產報要多久」的母體，把一個從未產出的東西算成一次成功的產報
    （階段 8 code review H-01）。那一次仍然要留紀錄——記在 `run_ended_at` 與
    `attempt_status`，兩者永遠會寫。
    """
    ended = draft_completed_at or iso_now()
    buckets = classify_degradations(degradations)
    blocks = [
        {
            "stage": item.get("stage"),
            "blocked": bool(item.get("blocked")),
            "violationCount": item.get("violation_count")
            if item.get("violation_count") is not None
            else item.get("violationCount"),
        }
        for item in rule_blocks or []
        if isinstance(item, dict)
    ]
    # **只有真的擋下來的才算「攔截項目」。** 稽核帳本刻意連「跑了但沒攔到」也記
    # （見 audit_events.record_rule_check），那是為了分辨「檢查通過」與「根本沒跑」；
    # 但成效統計要的是攔截次數，兩者不可混用。
    blocked_count = sum(1 for item in blocks if item["blocked"])
    hints = [
        {
            "aiQualityStatus": item.get("ai_quality_status") or item.get("aiQualityStatus"),
            "verdict": item.get("verdict"),
            "overallScore": item.get("overall_weighted_score")
            if item.get("overall_weighted_score") is not None
            else item.get("overallScore"),
            "ruleViolationCount": item.get("rule_violation_count")
            if item.get("rule_violation_count") is not None
            else item.get("ruleViolationCount"),
        }
        for item in ai_hints or []
        if isinstance(item, dict)
    ]

    fields: dict[str, Any] = {
        "run_ended_at": ended,
        "attempt_status": attempt_status,
        "stopped_at": stopped_at,
        "fallback_triggered": buckets["triggered"],
        "fallback_stale": buckets["stale"],
        "fallback_unavailable": buckets["unavailable"],
        "fallback_sources": _dumps(
            {"sources": buckets["sources"], "unclassified": buckets["unclassified"]}
        ),
        "rule_block_count": blocked_count,
        "rule_blocks": _dumps(blocks),
        "ai_hint_count": len(hints),
        "ai_hints": _dumps(hints),
    }
    if draft_available:
        fields["draft_completed_at"] = ended
        if collection_started_at:
            fields["draft_duration_ms"] = duration_ms(collection_started_at, ended)
    if agents is not None:
        fields["agent_durations"] = _dumps(
            [
                {
                    "agent": item.get("agent"),
                    "startedAt": item.get("started_at") or item.get("startedAt"),
                    "endedAt": item.get("ended_at") or item.get("endedAt"),
                    "durationMs": item.get("duration_ms")
                    if item.get("duration_ms") is not None
                    else item.get("durationMs"),
                    "status": item.get("status"),
                }
                for item in agents
                if isinstance(item, dict)
            ]
        )
    return _guarded("finish_draft", _do_update, run_id, fields, db_path)


def record_review_started(
    run_id: str,
    *,
    at: Optional[str] = None,
    db_path: str | Path | None = None,
) -> bool:
    """人工審核開始（HITL session 建立時由 workflow runtime 呼叫）。

    以 `COALESCE` 保留**第一次**的時間：一份報告可能被 resume 多次，審核開始只有一次。
    """
    stamp = at or iso_now()

    def _apply() -> None:
        with _connect(db_path) as conn:
            _ensure_schema(conn)
            with db.write_txn(conn):
                cursor = conn.execute(
                    "UPDATE run_metrics SET review_started_at = COALESCE(review_started_at, ?), "
                    "updated_at = ? WHERE run_id = ?",
                    (stamp, iso_now(), run_id),
                )
                if cursor.rowcount == 0:
                    raise LookupError(f"run_metrics row not found: {run_id}")

    return _guarded("record_review_started", _apply)


def record_review_ended(
    run_id: str,
    *,
    decision: Optional[str],
    at: Optional[str] = None,
    rejected: bool = False,
    modified_field_count: Optional[int] = None,
    modified_field_method: Optional[str] = None,
    db_path: str | Path | None = None,
) -> bool:
    """人工審核結束：決策、退回次數、修改欄位數。

    `rejected=True`（退回或要求修正）時 `human_rejection_count` 累加——**與 resume 次數
    分開**。既有的 `resumeCount` 把所有 resume 混在一起數，回答不了「被退回幾次」。
    """
    stamp = at or iso_now()

    def _apply() -> None:
        with _connect(db_path) as conn:
            _ensure_schema(conn)
            with db.write_txn(conn):
                row = conn.execute(
                    "SELECT review_started_at FROM run_metrics WHERE run_id = ?", (run_id,)
                ).fetchone()
                if row is None:
                    raise LookupError(f"run_metrics row not found: {run_id}")
                conn.execute(
                    """
                    UPDATE run_metrics SET
                        review_ended_at       = ?,
                        review_duration_ms    = ?,
                        final_decision        = ?,
                        human_rejection_count = human_rejection_count + ?,
                        modified_field_count  = COALESCE(?, modified_field_count),
                        modified_field_method = COALESCE(?, modified_field_method),
                        updated_at            = ?
                    WHERE run_id = ?
                    """,
                    (
                        stamp,
                        duration_ms(row["review_started_at"], stamp),
                        decision,
                        1 if rejected else 0,
                        modified_field_count,
                        modified_field_method,
                        iso_now(),
                        run_id,
                    ),
                )

    return _guarded("record_review_ended", _apply)


# ── 讀取 ────────────────────────────────────────────────────────

def _row_to_dict(row) -> dict:
    record = dict(row)
    record["agent_durations"] = _loads(record.get("agent_durations"), [])
    record["rule_blocks"] = _loads(record.get("rule_blocks"), [])
    record["ai_hints"] = _loads(record.get("ai_hints"), [])
    record["fallback_sources"] = _loads(
        record.get("fallback_sources"), {"sources": [], "unclassified": []}
    )
    return record


def get_run_metric(run_id: str, *, db_path: str | Path | None = None) -> Optional[dict]:
    with _connect(db_path) as conn:
        _ensure_schema(conn)
        row = conn.execute(
            "SELECT * FROM run_metrics WHERE run_id = ?", (run_id,)
        ).fetchone()
    return _row_to_dict(row) if row else None


def list_run_metrics(
    *,
    run_kind: Optional[str] = None,
    db_path: str | Path | None = None,
) -> list[dict]:
    sql = "SELECT * FROM run_metrics"
    params: list = []
    if run_kind:
        sql += " WHERE run_kind = ?"
        params.append(run_kind)
    sql += " ORDER BY created_at, run_id"
    with _connect(db_path) as conn:
        _ensure_schema(conn)
        rows = conn.execute(sql, params).fetchall()
    return [_row_to_dict(row) for row in rows]


# ── 產報流程用的計時器 ──────────────────────────────────────────

class StageTimer:
    """把「宣告階段開始／結束」與「量測耗時」綁在同一個動作上。

    `run_pipeline` 已經有一個 `_stage(name, status)` 在對前端播報進度。與其在每個
    agent 呼叫前後各補一行計時（七個地方、每個都可能漏），不如把計時掛進那個既有的
    唯一播報點——漏掉一個階段就等於前端也不會亮，不可能只漏量測。
    """

    def __init__(self) -> None:
        self._open: dict[str, str] = {}
        self.records: list[dict] = []

    def begin(self, stage: str, at: Optional[str] = None) -> None:
        self._open[stage] = at or iso_now()

    def end(self, stage: str, status: str, at: Optional[str] = None) -> None:
        ended = at or iso_now()
        started = self._open.pop(stage, None)
        self.records.append(
            {
                "agent": stage,
                "started_at": started,
                "ended_at": ended,
                "duration_ms": duration_ms(started, ended),
                "status": status,
            }
        )

    def observe(self, stage: str, status: str, at: Optional[str] = None) -> None:
        """依 `run_pipeline` 的 `_stage` 語意自動判斷這是開始還是結束。"""
        if status == "running":
            self.begin(stage, at)
        else:
            self.end(stage, status, at)

    def as_list(self) -> list[dict]:
        """已完成的階段紀錄；**還開著的階段也要吐出來**（帶 `status="incomplete"`）。

        流程中途 raise 時那個階段永遠不會收到 done/error。把它丟掉會讓「跑到一半炸了」
        看起來像「這個階段不存在」。
        """
        pending = [
            {
                "agent": stage,
                "started_at": started,
                "ended_at": None,
                "duration_ms": None,
                "status": "incomplete",
            }
            for stage, started in self._open.items()
        ]
        return [*self.records, *pending]


def collect_rule_blocks(entries: Iterable[dict]) -> list[dict]:
    """把 `audit_events.record_rule_check` 的呼叫參數整理成統計用的形狀。"""
    return [
        {
            "stage": entry.get("stage"),
            "blocked": bool(entry.get("blocked")),
            "violation_count": len(entry.get("errors") or []),
        }
        for entry in entries or []
        if isinstance(entry, dict)
    ]
