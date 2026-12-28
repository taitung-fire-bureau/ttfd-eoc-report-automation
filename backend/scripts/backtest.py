"""
Backtest harness for historical typhoon events.

Usage:
    python -m backend.scripts.backtest --event 海葵 --start 2023-09-03T00:00 \
        --end 2023-09-05T00:00 --step-hours 3

For each T tick it loads a snapshot under `tests/fixtures/backtest/{event}/T+{hh}.json`
(if present), pipes it through rules_library + degradation, and records
exceptions in a Markdown exception log.

This is a scaffolding version — real snapshots are added incrementally.
Missing snapshots are logged as `snapshot-missing` so the run still completes.
"""
from __future__ import annotations

import argparse
import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import List

from backend.services.degradation import build_degraded_payload
from backend.services.rules_library import (
    apply_stt_corrections,
    check_forbidden_terms,
    rules_version,
)

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_ROOT = ROOT / "tests" / "fixtures" / "backtest"


def _load_snapshot(event: str, t_hours: int) -> dict | None:
    path = FIXTURE_ROOT / event / f"T+{t_hours:02d}.json"
    if not path.exists():
        return None
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def _phase_for(t_hours: int, total_hours: int) -> str:
    ratio = t_hours / max(total_hours, 1)
    if ratio < 0.15:
        return "Onset"
    if ratio < 0.45:
        return "Escalation"
    if ratio < 0.65:
        return "Peak"
    if ratio < 0.9:
        return "Stabilization"
    return "Resolution"


def run_backtest(
    event: str,
    start: datetime,
    end: datetime,
    step_hours: int = 3,
) -> List[dict]:
    exceptions: List[dict] = []
    total_hours = int((end - start).total_seconds() // 3600)
    previous: dict = {}
    idx = 0
    tick_no = 0  # B1: 對齊 workflow state 之 report_seq；T+00 = seq=1

    for t_offset in range(0, total_hours + 1, step_hours):
        tick_no += 1
        tick_time = start + timedelta(hours=t_offset)
        snapshot = _load_snapshot(event, t_offset)

        if snapshot is None:
            exceptions.append({
                "idx": idx,
                "event": event,
                "t": f"T+{t_offset:02d}h",
                "tick_time": tick_time.isoformat(timespec="minutes"),
                "phase": _phase_for(t_offset, total_hours),
                "failure_point": "snapshot-loader",
                "issue_type": "snapshot-missing",
                "description": f"缺少 {FIXTURE_ROOT}/{event}/T+{t_offset:02d}.json",
                "degradable": "N/A",
                "suggested_action": "補件 / 產出 mock 快照",
            })
            idx += 1
            continue

        text_block = snapshot.get("narrative", "")
        corrected, applied = apply_stt_corrections(text_block)
        forbidden_hits = check_forbidden_terms(corrected)

        payload, report = build_degraded_payload(
            current=snapshot.get("fields", {}),
            previous=previous,
            previous_delta_hours=step_hours,
            report_seq=tick_no,   # B1: 啟用 F6 早期報邏輯（seq ≤ 3 之 CRITICAL 缺漏轉 field_notes）
        )

        for reason in report.reject_reasons:
            exceptions.append({
                "idx": idx,
                "event": event,
                "t": f"T+{t_offset:02d}h",
                "tick_time": tick_time.isoformat(timespec="minutes"),
                "phase": _phase_for(t_offset, total_hours),
                "failure_point": "Hard Gate",
                "issue_type": "critical-field-missing",
                "description": reason,
                "degradable": "否",
                "suggested_action": "人工補件",
            })
            idx += 1

        for name, notice in report.field_notes.items():
            exceptions.append({
                "idx": idx,
                "event": event,
                "t": f"T+{t_offset:02d}h",
                "tick_time": tick_time.isoformat(timespec="minutes"),
                "phase": _phase_for(t_offset, total_hours),
                "failure_point": "Second Path",
                "issue_type": "field-blank",
                "description": f"{name}：{notice}",
                "degradable": "是",
                "suggested_action": "降級輸出",
            })
            idx += 1

        for name, src in report.reused_fields.items():
            exceptions.append({
                "idx": idx,
                "event": event,
                "t": f"T+{t_offset:02d}h",
                "tick_time": tick_time.isoformat(timespec="minutes"),
                "phase": _phase_for(t_offset, total_hours),
                "failure_point": "Second Path",
                "issue_type": "field-reused",
                "description": f"{name} 延用 {src}",
                "degradable": "是",
                "suggested_action": "沿用上批",
            })
            idx += 1

        for hit in forbidden_hits:
            exceptions.append({
                "idx": idx,
                "event": event,
                "t": f"T+{t_offset:02d}h",
                "tick_time": tick_time.isoformat(timespec="minutes"),
                "phase": _phase_for(t_offset, total_hours),
                "failure_point": "Format Gate",
                "issue_type": "forbidden-term",
                "description": f"{hit['term']}：{hit['reason']}",
                "degradable": "否",
                "suggested_action": "規則庫新增 / A5 重寫",
            })
            idx += 1

        if applied:
            exceptions.append({
                "idx": idx,
                "event": event,
                "t": f"T+{t_offset:02d}h",
                "tick_time": tick_time.isoformat(timespec="minutes"),
                "phase": _phase_for(t_offset, total_hours),
                "failure_point": "STT Corrector",
                "issue_type": "stt-autocorrected",
                "description": "; ".join(
                    f"{a['wrong']}→{a['correct']}" for a in applied
                ),
                "degradable": "是",
                "suggested_action": "保留修正，回饋規則庫",
            })
            idx += 1

        previous = payload

    return exceptions


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Historical typhoon backtest runner")
    p.add_argument("--event", required=True, help="typhoon name, e.g. 海葵")
    p.add_argument("--start", required=True, help="ISO datetime, event onset")
    p.add_argument("--end", required=True, help="ISO datetime, event resolution")
    p.add_argument("--step-hours", type=int, default=3)
    p.add_argument("--output", type=Path, default=None, help="output JSON path")
    return p


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    args = _build_parser().parse_args(argv)

    start = datetime.fromisoformat(args.start)
    end = datetime.fromisoformat(args.end)
    logger.info("rules_library version=%s", rules_version())
    logger.info("backtest event=%s window=%s→%s step=%dh", args.event, start, end, args.step_hours)

    exceptions = run_backtest(args.event, start, end, args.step_hours)

    output = args.output or ROOT / "output" / f"backtest_{args.event}.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8") as f:
        json.dump({
            "event": args.event,
            "window": {"start": start.isoformat(), "end": end.isoformat()},
            "step_hours": args.step_hours,
            "rules_version": rules_version(),
            "exception_count": len(exceptions),
            "exceptions": exceptions,
        }, f, ensure_ascii=False, indent=2)

    logger.info("wrote %d exceptions → %s", len(exceptions), output)


if __name__ == "__main__":
    main()
