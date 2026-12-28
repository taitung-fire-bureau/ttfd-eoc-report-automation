"""回溯產報 CLI（Phase C + D）。

從黃金資料集 Excel（歷年處置報告_依事件/<event>/_golden/<name>_golden.xlsx）讀取某一報次，
組裝成 report_composer 吃得下的 state（raw_evidence / d_state_vector / report_seq），呼叫
backend.services.report_composer.compose_markdown() 產出 AI 版處置報告 Markdown，並另存
中介 state JSON 供稽核 / 重跑。

設計重點：
- **不動既有 agents / composer 邏輯**，純粹組 state 後呼叫既有 deterministic 產報函式。
- **轉換層補格式落差**：人工版風速以「蒲福風級」記錄，composer 期望 m/s 後再換算回級；
  本腳本以各級中點 m/s 反推，讓 composer 還原出與人工版相同的風級（見 _level_to_ms）。

用法：
    python -m backend.scripts.replay_generate --event 山陀兒 --seq 1
    python -m backend.scripts.replay_generate --event 山陀兒 --all
"""
from __future__ import annotations

import argparse
import io
import json
import sys
from pathlib import Path

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.scripts._safe_paths import (  # noqa: E402
    resolve_under,
    safe_child,
    sequence_filename,
    validate_component,
)
from backend.services.report_composer import compose_markdown  # noqa: E402

EVENT_DIR = ROOT / "歷年處置報告_依事件"

# 蒲福風級 → 代表 m/s（各級區間中點，餵回 composer 可還原同一風級）
_LEVEL_MS = {
    0: 0.0, 1: 0.9, 2: 2.5, 3: 4.4, 4: 6.7, 5: 9.4, 6: 12.3,
    7: 15.5, 8: 18.9, 9: 22.6, 10: 26.5, 11: 30.6, 12: 34.0,
}


def _level_to_ms(level):
    """風級 → 代表 m/s。空值回 None。"""
    if level is None or level == "":
        return None
    try:
        lv = int(round(float(level)))
    except (ValueError, TypeError):
        return None
    return _LEVEL_MS.get(max(0, min(12, lv)))


def _minguo_to_iso(text) -> str:
    """民國日期字串 → ISO8601（+08:00）。例：'113/09/29 23:00' → '2024-09-29T23:00:00+08:00'。
    容錯全形冒號與多種分隔；解析失敗回空字串。"""
    if not text:
        return ""
    s = str(text).strip().replace("：", ":").replace("．", ".").replace(".", "/")
    try:
        date_part, _, time_part = s.partition(" ")
        y, m, d = (int(x) for x in date_part.replace("-", "/").split("/")[:3])
        hh, mm = 0, 0
        if time_part:
            bits = time_part.split(":")
            hh = int(bits[0])
            mm = int(bits[1]) if len(bits) > 1 else 0
        year = y + 1911 if y < 1911 else y
        return f"{year:04d}-{m:02d}-{d:02d}T{hh:02d}:{mm:02d}:00+08:00"
    except (ValueError, IndexError):
        return ""


def _find_golden(event: str) -> Path:
    """找符合 *<event>* 的事件資料夾下的 _golden/*.xlsx。"""
    event = validate_component(event, label="event")
    for d in EVENT_DIR.iterdir():
        if d.is_dir() and event in d.name:
            cands = list((d / "_golden").glob("*.xlsx"))
            if cands:
                return cands[0]
    raise FileNotFoundError(f"找不到 {event} 的 _golden/*.xlsx（先用 build_golden 產生）")


def _rows(ws):
    headers = [c.value for c in ws[1]]
    for row in ws.iter_rows(min_row=2, values_only=True):
        if all(v is None for v in row):
            continue
        yield dict(zip(headers, row, strict=False))


def build_state(xlsx: Path, seq: int, event: str) -> dict:
    wb = load_workbook(xlsx, data_only=True)
    summary: dict = next((r for r in _rows(wb["報次總表"]) if r.get("seq") == seq), {})
    raw_evidence: list = []

    for r in _rows(wb["雨量"]):
        if r.get("seq") != seq:
            continue
        content = {"township": r.get("township") or "", "station_name": r.get("station_name") or ""}
        for k in ("rainfall_1hr", "rainfall_3hr", "rainfall_24hr"):
            if r.get(k) not in (None, ""):
                content[k] = float(r[k])
        raw_evidence.append({"source_type": "CWA_API", "content": content})

    for r in _rows(wb["風速"]):
        if r.get("seq") != seq:
            continue
        content = {"township": r.get("township") or "", "station_name": r.get("station_name") or ""}
        ws_ms = _level_to_ms(r.get("wind_speed"))
        gs_ms = _level_to_ms(r.get("gust_speed"))
        if ws_ms is not None:
            content["wind_speed"] = ws_ms
        if gs_ms is not None:
            content["gust_speed"] = gs_ms
        if r.get("wind_direction"):
            content["wind_direction"] = r["wind_direction"]
        raw_evidence.append({"source_type": "CWA_API", "content": content})

    for r in _rows(wb["災情事件"]):
        if r.get("seq") != seq:
            continue
        content = {
            "category": r.get("category") or "",
            "department": r.get("department") or "",
            "content": r.get("content") or "",
            "township": r.get("township") or "",
        }
        raw_evidence.append({"source_type": "Fire_Dept_Scraper", "content": content})

    timestamp = _minguo_to_iso(summary.get("統計截止時間"))
    compiled_time = _minguo_to_iso(summary.get("彙整時間"))
    return {
        "run_id": event,
        "report_seq": seq,
        "d_state_vector": {"timestamp": timestamp},
        "compiled_time": compiled_time,                 # composer Fix1：回溯彙整時間
        "work_school": summary.get("停班停課情形") or "",  # composer Fix2：上班上課實況
        "raw_evidence": raw_evidence,
        "_golden_summary": summary,  # 供稽核；compose_markdown 不讀此欄
    }


def generate(event: str, seq: int):
    event_name = validate_component(event, label="event")
    state_filename = sequence_filename(seq, ".json")
    report_filename = sequence_filename(seq, ".md")
    xlsx = _find_golden(event_name)
    event_dir = resolve_under(xlsx.parent.parent, ROOT, label="golden event directory")
    state = build_state(xlsx, seq, event_name)

    # Phase C 產出：中介 state JSON
    fixture_root = resolve_under(ROOT / "tests" / "fixtures" / "backtest", ROOT,
                                 label="backtest fixture root")
    fixture_dir = safe_child(fixture_root, event_name, label="event")
    fixture_dir.mkdir(parents=True, exist_ok=True)
    state_path = safe_child(fixture_dir, state_filename, label="state filename")
    with io.open(state_path, "w", encoding="utf-8") as f:
        json.dump({k: v for k, v in state.items() if not k.startswith("_")},
                  f, ensure_ascii=False, indent=2)

    # Phase D 產出：AI 版報告 Markdown
    body = compose_markdown(state, narrative=state["_golden_summary"].get("災情簡要敘述"))
    out_dir = safe_child(event_dir, "_ai_output", label="AI report directory")
    out_dir.mkdir(parents=True, exist_ok=True)
    md_path = safe_child(out_dir, report_filename, label="report filename")
    with io.open(md_path, "w", encoding="utf-8") as f:
        f.write(body)
    return state_path, md_path


def main() -> int:
    ap = argparse.ArgumentParser(description="回溯產報（golden xlsx → AI 報告 md）")
    ap.add_argument("--event", required=True, help="事件名（資料夾含此字串），如 山陀兒")
    ap.add_argument("--seq", type=int, help="單一報次")
    ap.add_argument("--all", action="store_true", help="產所有報次（依報次總表）")
    args = ap.parse_args()

    if args.all:
        xlsx = _find_golden(args.event)
        wb = load_workbook(xlsx, data_only=True)
        seqs = sorted({r["seq"] for r in _rows(wb["報次總表"]) if r.get("seq") is not None})
    elif args.seq is not None:
        seqs = [args.seq]
    else:
        ap.error("需指定 --seq N 或 --all")

    for s in seqs:
        sp, mp = generate(args.event, s)
        sys.stderr.write(f"[seq {s}] state={sp.name} md={mp.name}\n")
    sys.stderr.write(f"完成 {len(seqs)} 報。\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
