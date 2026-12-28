"""Complete, source-bound input for future key-action organization and scoring.

This module does not infer facts, paraphrase, call a model, or approve a report.
An organization plan can only reference immutable source spans, never supply
replacement prose. Numeric spans are lexical references, not inferred metrics.
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from copy import deepcopy

from backend.services.report_composer import CATEGORY_ROUTING
from backend.services.value_provenance import extract_numeric_tokens


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    default=str).encode("utf-8")).hexdigest()


def _snapshot_digest(pack):
    # JS JSON round trips turn 20.0 into 20. Numeric mentions are floats from
    # the extractor; restore that representation before hashing, including v1.
    canonical = deepcopy({k: v for k, v in pack.items() if k != "digest"})
    for record in canonical.get("records", []):
        for mention in record.get("numeric_mentions", []):
            value = mention.get("value")
            if type(value) in (int, float):
                mention["value"] = float(value)
    return _digest(canonical)


def build_action_evidence(state, *, chunk_chars=2400):
    if not isinstance(chunk_chars, int) or isinstance(chunk_chars, bool) or chunk_chars < 1:
        raise ValueError("chunk_chars must be a positive integer")
    records, segments, issues = [], [], []
    for key in ("case_control_summary", "case_remark"):
        if state.get(key):
            issues.append({"field": key, "reason": "額外摘要或備註尚未逐段連結來源，不能宣稱全章已涵蓋"})
    for index, raw in enumerate(state.get("raw_evidence") or []):
        if not isinstance(raw, dict):
            continue
        content = raw.get("content")
        if not isinstance(content, dict):
            if raw.get("source_type") == "Fire_Dept_Scraper":
                issues.append({"input_index": index, "reason": "通報內容不是可辨識的結構資料"})
            continue
        if raw.get("source_type") != "Fire_Dept_Scraper" and "category" not in content:
            continue
        category = str(content.get("category") or "").strip()
        route = CATEGORY_ROUTING.get(category)
        # Only events actually routed to chapter 2 belong in its coverage denominator.
        if route not in (None, "important_msg"):
            continue
        text = content.get("content")
        if not isinstance(text, str) or not text.strip():
            issues.append({"input_index": index, "reason": "重點處置通報缺少原文", "category": category})
            continue
        source = deepcopy(raw.get("source")) if isinstance(raw.get("source"), dict) else None
        linked = bool(source and all(source.get(k) for k in
                      ("source_system", "source_locator", "source_field", "source_record_id")))
        record_id = f"ACTION-{index + 1}-{_digest([source, text])[:12]}"
        record = {"id": record_id, "input_index": index,
                  "evidence_id": raw.get("evidence_id"), "category": category,
                  "department": content.get("department"),
                  "observation_time": raw.get("observation_time") or content.get("timestamp")
                      or (source or {}).get("observation_time"),
                  "section": "重要即時訊息" if route == "important_msg" else "案件管制",
                  "source": source, "source_status": "linked" if linked else "unlinked",
                  "original_text": text, "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                  "segment_ids": []}
        if not linked:
            issues.append({"record_id": record_id, "reason": "缺少可追溯的來源位置"})
        for start in range(0, len(text), chunk_chars):
            end = min(start + chunk_chars, len(text))
            segment_id = f"{record_id}:{start}-{end}"
            record["segment_ids"].append(segment_id)
            segments.append({"id": segment_id, "record_id": record_id, "start": start,
                             "end": end, "quote": text[start:end]})
        # Extract from full text, so a chunk boundary cannot split a number silently.
        record["numeric_mentions"] = [
            {"text": token["raw"], "value": token["value"], "line_no": token["line_no"],
             "start": token["start"], "end": token["end"]}
            for token in extract_numeric_tokens(text)]
        records.append(record)
    pack = {"schema_version": 1, "chapter": "重點處置作為",
            "mode": "source_preparation_only", "records": records, "segments": segments,
            "issues": issues, "status": "needs_source_review" if issues else "ready",
            "coverage": {"records": len(records), "segments": len(segments),
                         "source_characters": sum(len(r["original_text"]) for r in records),
                         "omitted_characters": 0,
                         "linked_records": sum(r["source_status"] == "linked" for r in records)},
            "scope_note": "僅涵蓋看板原文路由至案件管制及重要即時訊息的通報；未推定地點、狀態或補寫事實。"}
    pack["digest"] = _snapshot_digest(pack)
    return pack


def validate_organization_plan(pack, plan):
    """Validate a future model's ordering/grouping without trusting generated facts."""
    if pack.get("digest") != _snapshot_digest(pack):
        raise ValueError("來源快照指紋不符")
    if pack.get("status") != "ready":
        raise ValueError("來源尚未完整，不可使用 AI 整理提案")
    if not isinstance(plan, dict) or set(plan) != {"source_digest", "groups"} or plan["source_digest"] != pack["digest"]:
        raise ValueError("整理提案未綁定本次來源快照")
    groups = plan["groups"]
    if not isinstance(groups, list) or any(not isinstance(g, dict) or set(g) != {"segment_ids"}
                                          or not isinstance(g["segment_ids"], list) or not g["segment_ids"] for g in groups):
        raise ValueError("整理提案只能提供來源段落編號，不接受改寫文字")
    ids = [sid for group in groups for sid in group["segment_ids"]]
    if any(not isinstance(sid, str) for sid in ids):
        raise ValueError("來源段落編號格式錯誤")
    expected = [s["id"] for s in pack["segments"]]
    if Counter(ids) != Counter(expected):
        raise ValueError("整理提案有遺漏、重複或不存在的來源段落")
    # Within each event, preserve narrative order (dates, negatives, and qualifications).
    positions = {sid: index for index, sid in enumerate(ids)}
    for record in pack["records"]:
        order = [positions[sid] for sid in record["segment_ids"]]
        if order != sorted(order):
            raise ValueError("不得倒置同筆通報的原文順序")
    segments = {s["id"]: s for s in pack["segments"]}
    return [[deepcopy(segments[sid]) for sid in group["segment_ids"]] for group in groups]
