"""證據統計的純函式層（階段 8）。

**沒有任何 I/O。** 讀檔與寫檔在 `backend/scripts/evidence_manifest.py`，這裡只負責
「一堆列 → 一組數字」。分開的理由很實際：對外簡報引用的每一個數字都出自這裡，
而統計錯誤是安靜的——不會有例外、不會有紅字，只會有一個看起來很合理的錯數字。
所以這一層必須能被測試直接、密集地打。

## 六條統計規則（階段 8 要求）在這裡的落點

1. **retry 不算新的產報** → `aggregate_runs` 只把 `retry_of_run_id IS NULL` 的列
   算進 `production_count`；`attempt_no > 1` 的部分計入 `retry_count`。
2. **skipped 不算 passed** → `summarize_tests` 四個桶各自獨立，並驗
   `passed + failed + errors + skipped == total`，對不上就是解析壞了，直接報錯。
3. **三種產報分開** → 一切統計先 group by `run_kind`，**不提供混合總計**。
4. **fallback 依明確定義** → 三桶（觸發／過期／無備援）＋一桶未分類，永不合併。
5. **簡報數字由 manifest 產生** → `deck_figures` 從這裡的輸出取，不手寫。
6. **耗時給個別值／平均／中位數／樣本數** → `numeric_stats`，且 `n=0` 時
   平均與中位數是 `None`，**不是 0**。
"""
from __future__ import annotations

import json
import statistics
from typing import Any, Iterable, Mapping, Optional, Sequence

from backend.services.run_metrics import RUN_KINDS

#: 測試結果的四個桶。`absent`（沒有這份輸入）不在其中——它不是一種測試結果。
TEST_BUCKETS = ("passed", "failed", "errors", "skipped")

SUITE_PRESENT = "present"
SUITE_ABSENT = "absent"


# ── 基本統計 ────────────────────────────────────────────────────

def numeric_stats(values: Optional[Iterable[Any]]) -> dict:
    """個別值、平均、中位數、樣本數（階段 8 要求 6）。

    `None` 與非數值一律略過並計入 `ignored`——把它們當成 0 會把平均往下拉，
    產生一個「看起來很快」的假數字。樣本數為 0 時 `mean`／`median` 是 `None`，
    因為「沒有樣本」與「平均是 0」是兩件事。
    """
    cleaned: list[float] = []
    ignored = 0
    for value in values or []:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            ignored += 1
            continue
        cleaned.append(float(value))
    if not cleaned:
        return {
            "n": 0, "values": [], "mean": None, "median": None,
            "min": None, "max": None, "ignored": ignored,
        }
    return {
        "n": len(cleaned),
        "values": cleaned,
        "mean": round(statistics.fmean(cleaned), 3),
        "median": round(statistics.median(cleaned), 3),
        "min": min(cleaned),
        "max": max(cleaned),
        "ignored": ignored,
    }


# ── 產報列的去重與彙總 ──────────────────────────────────────────

def dedupe_runs(rows: Sequence[Mapping]) -> list[dict]:
    """同一個 `run_id` 只留一列（取 `updated_at` 最新者）。

    `run_metrics` 的主鍵就是 `run_id`，正常情況下不會重複。這道防線是給**匯入**用的：
    合併多台機器的匯出、或把舊 JSON 併進來時，重複列會讓每一個計數都翻倍，
    而且完全看不出來。缺 `run_id` 的列直接丟棄——沒有身分的列無法去重。
    """
    latest: dict[str, dict] = {}
    for row in rows or []:
        run_id = (row or {}).get("run_id")
        if not run_id:
            continue
        existing = latest.get(run_id)
        if existing is None or str(row.get("updated_at") or "") >= str(
            existing.get("updated_at") or ""
        ):
            latest[run_id] = dict(row)
    return list(latest.values())


def _as_json(value: Any, fallback: Any) -> Any:
    if value is None or value == "":
        return fallback
    if isinstance(value, (list, dict)):
        return value
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return fallback


def _elapsed_ms(started_at: Any, ended_at: Any) -> Optional[int]:
    """兩個 ISO 時戳的毫秒差。任一端缺席或解析不了 → `None`，**不是 0**。

    刻意在這裡再算一次而不存成欄位：時戳本來就都在列上，多一個衍生欄位就多一個
    會與來源不一致的機會。
    """
    from backend.services.run_metrics import duration_ms

    if not isinstance(started_at, str) or not isinstance(ended_at, str):
        return None
    return duration_ms(started_at, ended_at)


def _count_by(items: Iterable[Any], key) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in items:
        name = key(item)
        if name is None:
            name = "unknown"
        counts[str(name)] = counts.get(str(name), 0) + 1
    return counts


def _empty_bucket() -> dict:
    return {
        "production_count": 0,
        "retry_count": 0,
        "attempt_total": 0,
        "draft_duration_ms": numeric_stats([]),
        "attempt_duration_ms": numeric_stats([]),
        "review_duration_ms": numeric_stats([]),
        "attempt_status": {},
        "agent_duration_ms": {},
        "fallback": {
            "triggered": 0, "stale": 0, "unavailable": 0,
            "unclassified": 0, "by_source": {},
        },
        "rule_blocks": {"total": 0, "by_stage": {}},
        "ai_hints": {"total": 0, "by_status": {}},
        "human": {
            "rejections": 0,
            "modified_fields": numeric_stats([]),
            "modified_methods": {},
        },
        "final_decisions": {},
        "stopped_at": {},
    }


def aggregate_runs(rows: Sequence[Mapping]) -> dict:
    """依 `run_kind` 分組彙總。**刻意不回傳跨 run_kind 的合計。**

    合計一旦存在，就會有人引用它並說成「系統跑了 N 次」——而其中可能大半是模擬演練
    與歷史回溯。要合計請自己在有脈絡的地方相加，並且說清楚加了哪幾種。

    耗時統計**只取正式產報列**（`retry_of_run_id IS NULL`）；重試的耗時另外放在
    `retry_duration_ms`。理由：重試多半發生在失敗之後，把它併進母體會讓「產報要多久」
    這個數字同時混進「失敗重來要多久」。
    """
    deduped = dedupe_runs(rows)
    buckets: dict[str, dict] = {kind: _empty_bucket() for kind in RUN_KINDS}
    retry_durations: dict[str, list] = {kind: [] for kind in RUN_KINDS}
    draft_durations: dict[str, list] = {kind: [] for kind in RUN_KINDS}
    attempt_durations: dict[str, list] = {kind: [] for kind in RUN_KINDS}
    review_durations: dict[str, list] = {kind: [] for kind in RUN_KINDS}
    modified_counts: dict[str, list] = {kind: [] for kind in RUN_KINDS}
    agent_durations: dict[str, dict[str, list]] = {kind: {} for kind in RUN_KINDS}

    for row in deduped:
        kind = row.get("run_kind")
        if kind not in buckets:
            kind = "unknown"
        bucket = buckets[kind]
        is_retry = bool(row.get("retry_of_run_id"))
        attempts = int(row.get("attempt_no") or 1)

        # 要求 1：同一份產報重跑幾次都只算一次產報，多出來的次數算重試。
        if is_retry:
            bucket["retry_count"] += 1
        else:
            bucket["production_count"] += 1
        bucket["retry_count"] += max(attempts - 1, 0)
        bucket["attempt_total"] += attempts

        # 草稿耗時：**只有真的產出草稿的那些次**才進母體。被 Format Gate 擋下、
        # 根本沒有草稿的那一次沒有 `draft_duration_ms`，自然不會混進「產報要多久」
        # （階段 8 code review H-01）。
        draft_ms = row.get("draft_duration_ms")
        (retry_durations if is_retry else draft_durations)[kind].append(draft_ms)

        # 這一次嘗試的總歷時：**不管有沒有產出草稿都算**。少了它，失敗的那些次
        # 在耗時統計上整個消失，失敗變成不佔時間。
        attempt_durations[kind].append(
            _elapsed_ms(row.get("collection_started_at"), row.get("run_ended_at"))
        )
        status = row.get("attempt_status")
        bucket["attempt_status"][str(status or "unfinished")] = (
            bucket["attempt_status"].get(str(status or "unfinished"), 0) + 1
        )

        if not is_retry:
            review_durations[kind].append(row.get("review_duration_ms"))
            modified_counts[kind].append(row.get("modified_field_count"))
            for agent in _as_json(row.get("agent_durations"), []):
                if not isinstance(agent, Mapping):
                    continue
                name = str(agent.get("agent") or "unknown")
                agent_durations[kind].setdefault(name, []).append(agent.get("durationMs"))

        fallback = bucket["fallback"]
        fallback["triggered"] += int(row.get("fallback_triggered") or 0)
        fallback["stale"] += int(row.get("fallback_stale") or 0)
        fallback["unavailable"] += int(row.get("fallback_unavailable") or 0)
        sources_blob = _as_json(row.get("fallback_sources"), {})
        if isinstance(sources_blob, Mapping):
            fallback["unclassified"] += len(sources_blob.get("unclassified") or [])
            for source in sources_blob.get("sources") or []:
                if not isinstance(source, Mapping):
                    continue
                label = f"{source.get('item') or 'unknown'}@{source.get('sourceSystem') or 'unknown'}"
                by_source = fallback["by_source"].setdefault(
                    label, {"triggered": 0, "stale": 0, "unavailable": 0, "unclassified": 0}
                )
                by_source[source.get("bucket") or "unclassified"] = (
                    by_source.get(source.get("bucket") or "unclassified", 0) + 1
                )

        blocked = [
            block for block in _as_json(row.get("rule_blocks"), [])
            if isinstance(block, Mapping) and block.get("blocked")
        ]
        bucket["rule_blocks"]["total"] += len(blocked)
        for stage, count in _count_by(blocked, lambda b: b.get("stage")).items():
            bucket["rule_blocks"]["by_stage"][stage] = (
                bucket["rule_blocks"]["by_stage"].get(stage, 0) + count
            )

        hints = [h for h in _as_json(row.get("ai_hints"), []) if isinstance(h, Mapping)]
        bucket["ai_hints"]["total"] += len(hints)
        for status, count in _count_by(hints, lambda h: h.get("aiQualityStatus")).items():
            bucket["ai_hints"]["by_status"][status] = (
                bucket["ai_hints"]["by_status"].get(status, 0) + count
            )

        bucket["human"]["rejections"] += int(row.get("human_rejection_count") or 0)
        method = row.get("modified_field_method")
        if method:
            bucket["human"]["modified_methods"][method] = (
                bucket["human"]["modified_methods"].get(method, 0) + 1
            )

        decision = row.get("final_decision")
        if decision:
            bucket["final_decisions"][decision] = (
                bucket["final_decisions"].get(decision, 0) + 1
            )
        stopped = row.get("stopped_at")
        if stopped:
            bucket["stopped_at"][stopped] = bucket["stopped_at"].get(stopped, 0) + 1

    for kind, bucket in buckets.items():
        bucket["draft_duration_ms"] = numeric_stats(draft_durations[kind])
        bucket["attempt_duration_ms"] = numeric_stats(attempt_durations[kind])
        bucket["retry_duration_ms"] = numeric_stats(retry_durations[kind])
        bucket["review_duration_ms"] = numeric_stats(review_durations[kind])
        bucket["human"]["modified_fields"] = numeric_stats(modified_counts[kind])
        bucket["agent_duration_ms"] = {
            agent: numeric_stats(values)
            for agent, values in sorted(agent_durations[kind].items())
        }
    return {
        "by_run_kind": buckets,
        "row_count": len(deduped),
        "duplicate_rows_dropped": max(len(rows or []) - len(deduped), 0),
        "note": (
            "刻意不提供跨 run_kind 的合計：正式實戰、模擬演練、歷史回溯是三種不同的東西，"
            "相加後的數字對外只會被讀成實戰次數。"
        ),
    }


# ── 稽核帳本事件 ────────────────────────────────────────────────

def dedupe_rule_block_events(events: Sequence[Mapping]) -> list[dict]:
    """稽核帳本的 `rule_block` 事件以 `(runId, stage)` 去重。

    一次產報會經過四關（A3／Format Gate／數值來源檢核／跨報數值檢核），每關各寫一筆。
    那是**四筆規則執行紀錄**，不是四次攔截；而同一關若因重試被寫兩次，也只能算一次。
    """
    seen: dict[tuple, dict] = {}
    for entry in events or []:
        event = entry.get("event") if isinstance(entry, Mapping) else None
        if not isinstance(event, Mapping):
            event = entry if isinstance(entry, Mapping) else None
        if not isinstance(event, Mapping) or event.get("event_class") != "rule_block":
            continue
        seen[(event.get("runId"), event.get("stage"))] = dict(event)
    return list(seen.values())


def count_rule_blocks(events: Sequence[Mapping]) -> dict:
    """從稽核帳本算「跑了幾關」與「真的擋下幾關」——這兩個數字必須分開。

    帳本刻意連「規則跑了但沒攔到」也記（見 `audit_events.record_rule_check`），
    因為「檢查通過」與「根本沒跑」對稽核是兩件事。統計時若把兩者混同，
    攔截次數會被灌成執行次數。
    """
    deduped = dedupe_rule_block_events(events)
    blocked = [event for event in deduped if event.get("blocked")]
    return {
        "checks_executed": len(deduped),
        "checks_blocked": len(blocked),
        "blocked_by_stage": _count_by(blocked, lambda e: e.get("stage")),
    }


# ── 測試結果 ────────────────────────────────────────────────────

def make_suite(
    name: str, *, passed: int, failed: int, errors: int, skipped: int,
    total: Optional[int] = None, source: Optional[str] = None,
) -> dict:
    """建一份測試套件結果，並當場驗四個桶加起來等於總數。

    加不起來代表解析寫錯了。讓它在產生 manifest 時就爆掉，好過在對外簡報上
    出現一個沒人算得回去的通過數。
    """
    computed = passed + failed + errors + skipped
    if total is None:
        total = computed
    if computed != total:
        raise ValueError(
            f"測試統計對不上：{name} passed+failed+errors+skipped={computed}，total={total}"
        )
    return {
        "name": name, "status": SUITE_PRESENT, "source": source,
        "passed": passed, "failed": failed, "errors": errors,
        "skipped": skipped, "total": total,
    }


def absent_suite(name: str, reason: str) -> dict:
    """輸入檔不存在。**不是 0 通過，是沒有這份資料。**"""
    return {"name": name, "status": SUITE_ABSENT, "reason": reason}


def parse_junit_xml(name: str, xml_text: str, *, source: Optional[str] = None) -> dict:
    """解析 pytest `--junitxml` 產出的 XML。

    passed 由 `tests - failures - errors - skipped` 推得——JUnit 沒有 passed 屬性，
    但四個桶必須加得回 total，`make_suite` 會替我們把關。
    """
    import xml.etree.ElementTree as ET

    root = ET.fromstring(xml_text)
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    tests = failures = errors = skipped = 0
    for suite in suites:
        tests += int(suite.get("tests") or 0)
        failures += int(suite.get("failures") or 0)
        errors += int(suite.get("errors") or 0)
        skipped += int(suite.get("skipped") or 0)
    return make_suite(
        name,
        passed=tests - failures - errors - skipped,
        failed=failures, errors=errors, skipped=skipped, total=tests, source=source,
    )


def parse_jest_json(name: str, payload: Mapping, *, source: Optional[str] = None) -> dict:
    """解析 jest `--json` 輸出。

    jest 的 `numPendingTests`（`it.skip`）與 `numTodoTests`（`it.todo`）都是**沒跑**，
    一律進 skipped 桶，不進 passed。
    """
    skipped = int(payload.get("numPendingTests") or 0) + int(payload.get("numTodoTests") or 0)
    return make_suite(
        name,
        passed=int(payload.get("numPassedTests") or 0),
        failed=int(payload.get("numFailedTests") or 0),
        errors=0,  # jest 把執行期錯誤算成 failed，不另立一桶
        skipped=skipped,
        total=int(payload.get("numTotalTests") or 0),
        source=source,
    )


def summarize_scenario_matrix(
    rows: Sequence[Mapping], *, source: Optional[str] = None
) -> dict:
    """失敗注入的情境矩陣（`results.jsonl`）——**刻意不併進 passed/failed 總數**。

    那份矩陣的格子有四種狀態：本套實測、既有測試背書、已知缺口、不適用。
    只有第一種是「這一套現場斷言過」。把總格數說成通過數，正是
    `failure_injection_report.py` 已經寫在報告裡的那條警語要防的事，
    這裡不能把它偷偷加回去。
    """
    counts = {"pass": 0, "delegated": 0, "gap": 0, "na": 0, "unknown": 0}
    seen: set[tuple] = set()
    for row in rows or []:
        if not isinstance(row, Mapping):
            continue
        key = (row.get("scenario_id"), row.get("checkpoint"))
        if key in seen:      # 重複座標只算一次（後寫覆蓋，不重複計數）
            continue
        seen.add(key)
        status = str(row.get("status") or "unknown")
        counts[status if status in counts else "unknown"] += 1
    return {
        "name": "failure_injection_matrix",
        "status": SUITE_PRESENT,
        "kind": "scenario_matrix",
        "source": source,
        "cells_total": len(seen),
        "asserted_here": counts["pass"],
        "delegated": counts["delegated"],
        "known_gap": counts["gap"],
        "not_applicable": counts["na"],
        "unknown": counts["unknown"],
        "note": (
            "格數不等於通過數：只有 asserted_here 是本套測試現場斷言的。"
            "delegated 引用別處的測試、na 是明確排除，兩者都不得計入通過數。"
        ),
    }


def summarize_tests(
    suites: Sequence[Mapping],
    *,
    scenario_matrix: Optional[Mapping] = None,
) -> dict:
    """把各套件加總。**只加 `status=present` 的**，缺席的另列 `absent`。

    缺一份輸入時總數變小是誠實的；把它當成 0 通過會讓通過率無聲地被稀釋，
    當成不存在則會讓人以為全部都跑過了。所以缺席要有名字、要看得見。
    """
    totals = {bucket: 0 for bucket in TEST_BUCKETS}
    totals["total"] = 0
    absent: list[dict] = []
    present: list[dict] = []
    for suite in suites or []:
        if suite.get("status") == SUITE_ABSENT:
            absent.append(dict(suite))
            continue
        present.append(dict(suite))
        for bucket in TEST_BUCKETS:
            totals[bucket] += int(suite.get(bucket) or 0)
        totals["total"] += int(suite.get("total") or 0)

    computed = sum(totals[bucket] for bucket in TEST_BUCKETS)
    if computed != totals["total"]:
        raise ValueError(
            f"測試統計總計對不上：四桶合計 {computed} ≠ total {totals['total']}"
        )
    return {
        "suites": present,
        "absent": absent,
        "totals": totals,
        "complete": not absent,
        "scenario_matrix": dict(scenario_matrix) if scenario_matrix else None,
        "note": (
            "skipped 自成一桶，不計入 passed；缺席的輸入列在 absent，"
            "不以 0 通過充數。情境矩陣另計，不併入本總計。"
        ),
    }
