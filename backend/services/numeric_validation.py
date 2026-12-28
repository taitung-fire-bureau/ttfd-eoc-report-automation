"""處置報告的當報精確來源、表內公式與固定 N-1 跨報檢核。"""
from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from typing import Any, Mapping, Optional, Sequence

from backend.utils.public_errors import public_reason
from backend.services import report_store


BLOCKING_SEVERITIES = {"P1", "P2"}


def normalize_event_key(value: Any) -> str:
    text = re.sub(r"\s+", "", str(value or "").strip().lower())
    # 來源模式與未知事件不是身分；給它們共用鍵會讓不同災害互借基準。
    return "" if text in {"real", "mock", "default", "unknown-event"} else text


def _check(rule_id: str, scope: str, status: str, message: str, *,
           severity: str = "P4", canonical_key: Optional[str] = None,
           current: Any = None, previous: Any = None,
           report_location: Optional[dict] = None,
           source_location: Optional[dict] = None) -> dict:
    return {
        "rule_id": rule_id,
        "scope": scope,
        "status": status,
        "severity": severity,
        "message": message,
        "canonical_key": canonical_key,
        "current": current,
        "previous": previous,
        "report_location": report_location,
        "source_location": source_location,
    }


def _current_values(records: Sequence[dict]) -> list[dict]:
    out = []
    for record in records or []:
        matches = record.get("matches") or []
        match = matches[0] if matches and isinstance(matches[0], dict) else {}
        key = match.get("canonical_key")
        if not key or str(key).startswith("text:"):
            continue
        if record.get("status") not in {"sourced", "derived"}:
            continue
        field_class = match.get("field_class") or "snapshot"
        if field_class in {"text", "no_data_placeholder"}:
            continue
        source = match.get("source") if isinstance(match.get("source"), dict) else {}
        out.append({
            "canonical_key": key,
            "value": record.get("value"),
            "rendered": record.get("rendered"),
            "field_class": field_class,
            "chapter": record.get("chapter"),
            "section": record.get("section"),
            "line_no": record.get("line_no"),
            "start": record.get("start"),
            "end": record.get("end"),
            "location_id": record.get("location_id"),
            "table_id": match.get("table_id"),
            "row_key": match.get("row_key") or match.get("row_label"),
            "column": match.get("column"),
            "source": source,
        })
    return out


def _placeholder_values(records: Sequence[dict]) -> list[dict]:
    """本報「看板沒回資料、範本照格式填 0」的欄位（W3）。

    `_current_values` 刻意把它們濾掉——它們不是可比的數值。但**濾掉不等於沒事**：
    上一報那格明明有真實資料、這一報卻只剩骨架，代表這一格從已知退回未知，
    必須擋下來（業務單位 2026-09-16 裁示）。所以另外抽一份出來給跨報比對用。

    ⚠ 與「確實查到而且真的是 0」（例：已全部復電）分野只在 `status`，
    不在數值大小——兩者在報告上都印 0。
    """
    out = []
    for record in records or []:
        if record.get("status") != "no_data_placeholder":
            continue
        matches = record.get("matches") or []
        match = matches[0] if matches and isinstance(matches[0], dict) else {}
        key = match.get("canonical_key")
        if not key or str(key).startswith("text:"):
            continue
        out.append({
            "canonical_key": key,
            "value": record.get("value"),
            "rendered": record.get("rendered"),
            "field_class": match.get("field_class") or "snapshot",
            "chapter": record.get("chapter"),
            "section": record.get("section"),
            "line_no": record.get("line_no"),
            "start": record.get("start"),
            "end": record.get("end"),
            "location_id": record.get("location_id"),
            "table_id": match.get("table_id"),
            "row_key": match.get("row_key") or match.get("row_label"),
            "column": match.get("column"),
            "source": {},
            "derivation": match.get("derivation"),
        })
    return out


def _baseline_values(baseline: Optional[dict]) -> list[dict]:
    out = []
    for value in (baseline or {}).get("values") or []:
        try:
            source = json.loads(value.get("source_json") or "{}")
        except (TypeError, json.JSONDecodeError):
            source = {}
        out.append({
            "status": value.get("status"),
            "canonical_key": value.get("canonical_key"),
            "value": value.get("value"),
            "rendered": value.get("rendered"),
            "field_class": value.get("field_class") or "snapshot",
            "chapter": value.get("chapter"),
            "section": value.get("section_name"),
            "line_no": value.get("line_no"),
            "start": value.get("start_offset"),
            "end": value.get("end_offset"),
            "location_id": value.get("location_id"),
            "table_id": value.get("table_id"),
            "row_key": value.get("row_label"),
            "column": value.get("column_name"),
            "source": source,
        })
    return [item for item in out if item.get("canonical_key")]


def _loc(value: Mapping[str, Any]) -> dict:
    return {
        "chapter": value.get("chapter"), "section": value.get("section"),
        "line_no": value.get("line_no"), "start": value.get("start"),
        "end": value.get("end"), "location_id": value.get("location_id"),
        "table_id": value.get("table_id"), "row_key": value.get("row_key"),
        "column": value.get("column"),
    }


def _source_loc(value: Mapping[str, Any]) -> dict:
    source = value.get("source") or {}
    return {
        "source_system": source.get("source_system"),
        "source_locator": source.get("source_locator"),
        "source_record_id": source.get("source_record_id"),
        "source_field": source.get("source_field"),
    }


def _intra_report_checks(values: Sequence[dict]) -> list[dict]:
    grouped: dict[tuple, dict[str, dict]] = defaultdict(dict)
    for value in values:
        grouped[(value.get("table_id"), value.get("row_key"))][str(value.get("column"))] = value
    checks: list[dict] = []

    def numeric(item: Optional[dict]) -> Optional[float]:
        if not item or isinstance(item.get("value"), bool):
            return None
        try:
            return float(item.get("value"))
        except (TypeError, ValueError):
            return None

    for (table_id, row_key), columns in grouped.items():
        if table_id == "shelter_rows":
            men, women, total = map(numeric, (columns.get("收容男"), columns.get("收容女"), columns.get("收容合計")))
            if None not in (men, women, total):
                ok = total == men + women
                target = columns["收容合計"]
                checks.append(_check(
                    "NV-I001", "intra_report", "passed" if ok else "failed",
                    f"收容合計應等於男+女：{total:g} vs {men:g}+{women:g}",
                    severity="P4" if ok else "P2", canonical_key=target.get("canonical_key"),
                    current=total, report_location=_loc(target), source_location=_source_loc(target)))
        elif table_id == "lifeline_rows":
            affect, repaired, remaining = map(numeric, (
                columns.get("影響數目"), columns.get("搶修完成（戶、處）"), columns.get("尚待修復（戶、處）")))
            if None not in (affect, repaired, remaining):
                ok = affect == repaired + remaining
                target = columns["影響數目"]
                checks.append(_check(
                    "NV-I002", "intra_report", "passed" if ok else "failed",
                    f"維生管線影響數應等於已修復+待修復：{affect:g} vs {repaired:g}+{remaining:g}",
                    severity="P4" if ok else "P2", canonical_key=target.get("canonical_key"),
                    current=affect, report_location=_loc(target), source_location=_source_loc(target)))
        elif table_id == "evacuation_rows":
            real, total = map(numeric, (columns.get("實際撤離"), columns.get("累計撤離")))
            if None not in (real, total):
                ok = total >= real
                target = columns["累計撤離"]
                checks.append(_check(
                    "NV-I003", "intra_report", "passed" if ok else "failed",
                    f"累計撤離不可小於本次實際撤離：{total:g} vs {real:g}",
                    severity="P4" if ok else "P2", canonical_key=target.get("canonical_key"),
                    current=total, report_location=_loc(target), source_location=_source_loc(target)))
    return checks


# 基準那一格若是這幾種狀態，它的數值不代表「已知的事實」，不可拿來比較。
# 目前 placeholder 報核不了所以撞不到；需求 6 一旦開放例外核可就會變成真的
# 比較漏洞——未知的 0 被當成已知的 0，增減算得煞有介事（外部審查計畫 第 6.5 節）。
_NOT_COMPARABLE_STATUSES = {"no_data_placeholder", "unsourced", "not_checked"}


def _cross_report_checks(current: Sequence[dict], previous: Sequence[dict],
                         placeholders: Sequence[dict] = ()) -> list[dict]:
    checks: list[dict] = []
    prev_map = {str(item["canonical_key"]): item for item in previous}
    current_map = {str(item["canonical_key"]): item for item in current}
    placeholder_map = {str(item["canonical_key"]): item for item in placeholders}

    # W3／業務單位 2026-09-16 裁示：上一報那格有真實資料、這一報卻只剩範本骨架，
    # 代表這一格從已知退回未知。報告上印出來就是 0，和「確實查到是 0」
    # （已全部復電、人員已撤回）長得一模一樣，所以必須在這裡分開。
    for key, item in placeholder_map.items():
        prior = prev_map.get(key)
        if prior is None:
            continue  # 上一報也沒有這格：沒有「退回未知」的問題，不誤報
        if prior.get("status") in _NOT_COMPARABLE_STATUSES:
            continue  # 兩報都是未知：擋了也訂正不出東西
        checks.append(_check(
            "NV-X005", "cross_report", "failed",
            f"上一報這一格有來源資料（{prior.get('rendered') or prior.get('value')}），"
            f"本報未自來源取得、由範本填 {item.get('rendered') or item.get('value')}；"
            f"報告上看起來是零但其實是未知。請回看板來源列補資料後重新產報。",
            severity="P2", canonical_key=key, current=item.get("value"),
            previous=prior.get("value"), report_location=_loc(item)))

    for key, item in current_map.items():
        prior = prev_map.get(key)
        if prior is None:
            checks.append(_check(
                "NV-X003", "cross_report", "new_field", "上一報沒有這個列欄，已記錄為新增欄位。",
                severity="P3", canonical_key=key, current=item.get("value"),
                report_location=_loc(item), source_location=_source_loc(item)))
            continue
        if prior.get("status") in _NOT_COMPARABLE_STATUSES:
            checks.append(_check(
                "NV-X006", "cross_report", "not_comparable",
                f"基準報這一格是未取得資料（{prior.get('status')}），"
                f"不可與本報數值比較；本報值 {item.get('rendered') or item.get('value')} 照常保留。",
                severity="P3", canonical_key=key, current=item.get("value"),
                previous=prior.get("value"),
                report_location=_loc(item), source_location=_source_loc(item)))
            continue
        try:
            now, before = float(item.get("value")), float(prior.get("value"))
        except (TypeError, ValueError):
            continue
        field_class = item.get("field_class") or "snapshot"
        if field_class in {"cumulative_strict", "cumulative_review"} and now < before:
            checks.append(_check(
                "NV-X001", "cross_report", "failed",
                f"累計型欄位較精確上一報倒退：{before:g} → {now:g}。請回看板來源列訂正並留原因、操作者與時間。",
                severity="P2", canonical_key=key, current=now, previous=before,
                report_location=_loc(item), source_location=_source_loc(item)))
        elif now != before:
            checks.append(_check(
                "NV-X002", "cross_report", "changed",
                f"快照型欄位變更：{before:g} → {now:g}（已記錄，不因變更本身阻擋）。",
                severity="P3", canonical_key=key, current=now, previous=before,
                report_location=_loc(item), source_location=_source_loc(item)))
        else:
            checks.append(_check(
                "NV-X000", "cross_report", "passed", "與精確上一報相同。",
                canonical_key=key, current=now, previous=before,
                report_location=_loc(item), source_location=_source_loc(item)))
    for key, prior in prev_map.items():
        # placeholder_map 裡的 key 已由 NV-X005 處理（那是「退回未知」不是「沒出現」）；
        # 再落一筆 NV-X004 會讓同一格出現兩種互相矛盾的說法。
        if key not in current_map and key not in placeholder_map:
            checks.append(_check(
                "NV-X004", "cross_report", "missing_field", "上一報存在、這一報未出現，請確認是否結案或來源漏列。",
                severity="P3", canonical_key=key, previous=prior.get("value")))
    return checks


def validate_numeric_report(
    *, run_id: str, event: str, report_seq: int,
    provenance_records: Sequence[dict], value_summary: Mapping[str, Any],
    draft_body: str = "", db_path=None,
) -> dict:
    """執行兩層自動檢核並強制保存；持久化失敗也 fail closed。"""
    event_key = normalize_event_key(event)
    current = _current_values(provenance_records)
    checks: list[dict] = []
    unverified = int(value_summary.get("unsourced_count") or 0)
    checks.append(_check(
        "NV-S001", "current_source", "passed" if unverified == 0 else "failed",
        f"當報精確來源檢核：{value_summary.get('total', 0)} 個數值，未驗證 {unverified} 個。",
        severity="P4" if unverified == 0 else "P2"))

    placeholders = _placeholder_values(provenance_records)
    baseline = None
    baseline_status = "not_applicable" if int(report_seq or 0) == 1 else "missing"
    if int(report_seq or 0) > 1 and not event_key:
        # 下游只認 missing 為「未做跨報比對」；細分理由另存，避免未知狀態被顯示成通過。
        baseline_status = "missing"
        checks.append(_check(
            "NV-B002", "baseline", "not_checked",
            "認不出事件身分，未查詢 N-1 核准基準，未做全欄位跨報比對。",
            severity="P3"))
    elif int(report_seq or 0) > 1:
        baseline = report_store.get_exact_approved_baseline(event_key, int(report_seq), db_path=db_path)
        if baseline is None:
            # W3（裁示 3）：由 P2 failed 改為 P3 標示。
            # 原本查無基準直接擋，造成「第一報沒核可 → 第二報永遠發不出去」的死結：
            # 跨報比對是「比得了就比」的檢核，不是發布的前提條件。
            # ⚠ 不擋不等於不說——status 用 missing_baseline（不是 passed），
            # 並且下面的 alerts 會收它，承辦人必須看得到本報沒做全欄位跨報比對。
            checks.append(_check(
                "NV-B001", "baseline", "missing_baseline",
                f"找不到同事件第 {int(report_seq) - 1} 報的已核准、自動檢核通過版本，"
                f"本報未做全欄位跨報比對（不因此阻擋發布）；不採用更舊報次替代。",
                severity="P3"))
        else:
            baseline_status = "found"
            checks.extend(_cross_report_checks(
                current, _baseline_values(baseline), placeholders))
    else:
        checks.append(_check(
            "NV-B000", "baseline", "not_applicable", "第一報沒有上一報，跨報檢核不適用。"))
    checks.extend(_intra_report_checks(current))

    blocked = any(
        check.get("severity") in BLOCKING_SEVERITIES and check.get("status") == "failed"
        for check in checks
    )
    status = "blocked" if blocked else (
        "warning" if any(check.get("severity") == "P3" and check.get("status") != "passed"
                         for check in checks) else "passed"
    )
    # warning 仍屬自動檢核通過，可發布；ledger validation_status 使用 passed/blocked 二值。
    validation_status = "blocked" if blocked else "passed"

    # 快照必須涵蓋所有報告 token（含 unsourced / placeholder），否則只改一個
    # 未驗證數字可能仍得到相同 snapshot id，無法精確識別這一版草稿。
    source_payload = []
    for record in provenance_records or []:
        matches = record.get("matches") or []
        source_payload.append({
            "provenance_id": record.get("provenance_id"),
            "status": record.get("status"),
            "value": record.get("value"),
            "rendered": record.get("rendered"),
            "location_id": record.get("location_id"),
            "matches": [
                {
                    "canonical_key": match.get("canonical_key"),
                    "field_class": match.get("field_class"),
                    "source": match.get("source"),
                }
                for match in matches if isinstance(match, dict)
            ],
        })
    canonical = json.dumps(source_payload, ensure_ascii=False, sort_keys=True, default=str,
                           separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    # 同一份來源內容可被不同產報 run 使用；snapshot row 仍須逐報可回查，不能因
    # content digest 相同而讓後一報悄悄共用前一報的 run_id 關聯。
    snapshot_key = hashlib.sha256(f"{run_id}\0{digest}".encode("utf-8")).hexdigest()
    snapshot_id = f"SVS-{snapshot_key[:20]}"
    baseline_run_id = (baseline or {}).get("run_id")
    result = {
        "status": status,
        "validationStatus": validation_status,
        "publicationAllowed": not blocked,
        "eventKey": event_key,
        "reportSeq": int(report_seq or 0),
        "sourceSnapshotId": snapshot_id,
        "sourceDigest": digest,
        "baseline": {
            "status": baseline_status,
            "reason": ("first_report" if int(report_seq or 0) <= 1 else
                       "no_event_key" if not event_key else
                       "no_approved_baseline" if baseline is None else None),
            "requiredReportSeq": int(report_seq or 0) - 1 if int(report_seq or 0) > 1 else None,
            "runId": baseline_run_id,
        },
        "summary": {
            "checked": int(value_summary.get("total") or 0),
            "unverified": unverified,
            "currentComparableFields": len(current),
            "failed": sum(1 for c in checks if c.get("status") == "failed"),
            "warnings": sum(1 for c in checks if c.get("severity") == "P3" and c.get("status") != "passed"),
        },
        "checks": checks,
        # missing_baseline／not_comparable 是 W3 新增的「沒比過」狀態。它們不阻擋，
        # 但一定要進 alerts——不擋又不說，承辦人會以為這一報是比過才通過的。
        "alerts": [c for c in checks if c.get("status") in {
            "failed", "changed", "new_field", "missing_field",
            "missing_baseline", "not_comparable", "not_checked"}],
    }

    try:
        report_store.record_source_snapshot(
            snapshot_id, run_id, event_key, int(report_seq or 0), digest,
            {"draft_sha256": hashlib.sha256((draft_body or "").encode("utf-8")).hexdigest(),
             "values": source_payload}, db_path=db_path)
        report_store.upsert_report(
            run_id, event=event, event_key=event_key, report_seq=int(report_seq or 0),
            status="awaiting_review", source_snapshot_id=snapshot_id,
            baseline_run_id=baseline_run_id, validation_status=validation_status,
            publication_blocked=blocked,
            payload={"numeric_validation": result["summary"]}, db_path=db_path)
        report_store.record_values(run_id, provenance_records, db_path=db_path)
        report_store.record_value_checks(
            run_id, checks, baseline_run_id=baseline_run_id, db_path=db_path)
    except Exception as exc:  # 稽核鏈寫不下來就不能發布
        failure = _check(
            "NV-P001", "persistence", "failed",
            public_reason(exc), severity="P1")
        result["checks"].append(failure)
        result["alerts"].append(failure)
        result["status"] = "blocked"
        result["validationStatus"] = "blocked"
        result["publicationAllowed"] = False
        result["summary"]["failed"] += 1
    return result
