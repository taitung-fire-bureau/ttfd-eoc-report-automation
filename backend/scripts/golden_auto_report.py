# -*- coding: utf-8 -*-
"""全章節 golden xlsx → 自動版處置報告 md（與人工歷史報告比對用）。

獨立腳本：對齊「全章節模板」schema（案件管制 / 平均風力級 / 上班上課情形 /
交通災情 / 撤離 / 收容 / 人命傷亡 / 維生管線…），組 state 後呼叫既有 compose_markdown
產出自動版報告，供 /report-diff 或人工逐章與人工歷史報告比對「是否顯著差異」。

與舊版 replay_generate.py（對舊 schema：災情事件 / wind_speed / 停班停課情形）
各自獨立、互不影響。本腳本**不修改任何既有程式**，僅 import 重用純函式：
    - backend.services.report_composer.compose_markdown
    - backend.scripts.replay_generate._level_to_ms / _minguo_to_iso

用法：
    python -m backend.scripts.golden_auto_report --event 山陀兒 --seq 9
    python -m backend.scripts.golden_auto_report --event 山陀兒 --all
"""
from __future__ import annotations

import argparse
import io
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
from backend.scripts.replay_generate import _level_to_ms, _minguo_to_iso  # noqa: E402
from backend.services.report_composer import compose_markdown  # noqa: E402

EVENT_DIR = ROOT / "歷年處置報告_依事件"

# 交通災情（大眾運輸）→ composer CATEGORY_ROUTING 的交通鍵（壹.六）
_TRAFFIC_OTHER = "交通運輸(鐵路、公車、船班、航空)"


def _find_golden(event: str) -> Path:
    """找事件夾下 _golden/*.xlsx，優先用擷取器產的 *_auto 版。"""
    event = validate_component(event, label="event")
    for d in EVENT_DIR.iterdir():
        if d.is_dir() and event in d.name:
            cands = list((d / "_golden").glob("*.xlsx"))
            if not cands:
                continue
            autos = [c for c in cands if "auto" in c.name.lower()]
            return (autos or cands)[0]
    raise FileNotFoundError(f"找不到 {event} 的 _golden/*.xlsx（先跑 extract_golden_from_reports）")


def _rows(wb, sheet: str):
    """逐列 yield dict（跳過全空列）；分頁不存在則不產出。"""
    if sheet not in wb.sheetnames:
        return
    ws = wb[sheet]
    headers = [c.value for c in ws[1]]
    for row in ws.iter_rows(min_row=2, values_only=True):
        if all(v is None for v in row):
            continue
        yield dict(zip(headers, row, strict=False))


def _s(v) -> str:
    return "" if v is None else str(v).strip()


def _disaster(category: str, content: str, department: str = "") -> dict:
    """組一筆 composer 吃得下的災情看板事件 evidence。"""
    return {"source_type": "Fire_Dept_Scraper",
            "content": {"category": category, "department": department, "content": content}}


def build_state(xlsx: Path, seq: int, event: str) -> dict:
    wb = load_workbook(xlsx, data_only=True)
    summary: dict = next((r for r in _rows(wb, "報次總表") if r.get("seq") == seq), {})
    ev: list = []

    # 雨量 → rainfall（雨量值 補進 rainfall_24hr）
    for r in _rows(wb, "雨量"):
        if r.get("seq") != seq:
            continue
        content: dict[str, object] = {"township": _s(r.get("township")), "station_name": _s(r.get("station_name"))}
        for k in ("rainfall_1hr", "rainfall_3hr", "rainfall_24hr"):
            if r.get(k) not in (None, ""):
                content[k] = float(r[k])
        if "rainfall_24hr" not in content and r.get("雨量值") not in (None, ""):
            content["rainfall_24hr"] = float(r["雨量值"])
        ev.append({"source_type": "CWA_API", "content": content})

    # 風速 → wind（蒲福風級 → 代表 m/s）
    for r in _rows(wb, "風速"):
        if r.get("seq") != seq:
            continue
        content = {"township": _s(r.get("township")), "station_name": _s(r.get("station_name"))}
        ws_ms = _level_to_ms(r.get("平均風力級"))
        gs_ms = _level_to_ms(r.get("陣風級"))
        if ws_ms is not None:
            content["wind_speed"] = ws_ms
        if gs_ms is not None:
            content["gust_speed"] = gs_ms
        if r.get("wind_direction"):
            content["wind_direction"] = _s(r.get("wind_direction"))
        ev.append({"source_type": "CWA_API", "content": content})

    # 交通災情：道路/公路 → 陸.三 交通災情表（structured）；
    #            鐵路/船舶/航空/客運（大眾運輸）→ 壹.六 交通狀況（routed evidence）
    traffic_incidents: list = []
    for r in _rows(wb, "交通災情"):
        if r.get("seq") != seq:
            continue
        kind = _s(r.get("類別"))
        if kind in ("道路", "公路"):
            traffic_incidents.append({"類別": kind, "內容": _s(r.get("內容")),
                                      "來源單位": _s(r.get("來源單位"))})
        else:
            body = (f"{kind}：" if kind else "") + _s(r.get("內容"))
            ev.append(_disaster(_TRAFFIC_OTHER, body, _s(r.get("來源單位"))))

    # 即時訊息 → 重要即時訊息
    for r in _rows(wb, "即時訊息"):
        if r.get("seq") != seq:
            continue
        msg = _s(r.get("訊息內容"))
        if msg:
            ev.append(_disaster("重要即時訊息", msg))

    # 案件管制 → catch-all（category=災情類別，不在路由表 → 落入「貳.一 案件管制」）
    for r in _rows(wb, "案件管制"):
        if r.get("seq") != seq:
            continue
        ev.append(_disaster(_s(r.get("災情類別")), _s(r.get("處理情形")), _s(r.get("處理單位"))))

    # ── 結構化分頁 → composer 表格章節（保留原欄名，composer 依欄名取值）──
    def _collect(sheet: str) -> list:
        return [{k: v for k, v in r.items() if k != "seq"}
                for r in _rows(wb, sheet) if r.get("seq") == seq]

    return {
        "run_id": event,
        "report_seq": seq,
        "d_state_vector": {"timestamp": _minguo_to_iso(summary.get("統計截止時間"))},
        "compiled_time": _minguo_to_iso(summary.get("彙整時間")),
        "work_school": _s(summary.get("上班上課情形")),
        "raw_evidence": ev,
        "_narrative": _s(summary.get("災情簡要敘述")),  # 底線開頭，compose_markdown 不讀
        # 壹章一行式摘要（取自報次總表）
        "summary_power": _s(summary.get("電力民生用水電信")),
        "summary_casualty": _s(summary.get("人員傷亡情形")),
        "warning_zone": _s(summary.get("警戒區域劃設")),
        "summary_river": _s(summary.get("河川水位概況")),
        "summary_shelter": _s(summary.get("疏散收容概況")),
        "fisher_relocation": _s(summary.get("漁工安置概況")),
        "stranded": _s(summary.get("滯留人數")),
        "case_remark": _s(summary.get("案件備註")),  # 貳.案件管制備註長文（貨輪紀實等）
        # 參~柒 結構化表格章節
        "river_levels": _collect("河川水位"),
        "flooding": _collect("淹水"),
        "water_facility": _collect("水利設施"),
        "emergency_setup": _collect("應變開設"),
        "debris_flow": _collect("土石流警戒"),
        "climbing_liaison": _collect("登山聯繫"),
        "evacuation_rows": _collect("撤離"),
        "shelter_rows": _collect("收容"),
        "casualty_rows": _collect("人命傷亡"),
        "lifeline_rows": _collect("維生管線"),
        "traffic_incidents": traffic_incidents,
        "equipment_dispatch": _collect("出動裝備"),
    }


def generate(event: str, seq: int) -> Path:
    event_name = validate_component(event, label="event")
    filename = sequence_filename(seq, ".md")
    xlsx = _find_golden(event_name)
    event_dir = resolve_under(xlsx.parent.parent, ROOT, label="golden event directory")
    state = build_state(xlsx, seq, event_name)
    body = compose_markdown(state, narrative=state.get("_narrative") or None)
    out_dir = safe_child(event_dir, "_auto_report", label="golden report directory")
    out_dir.mkdir(parents=True, exist_ok=True)
    md = safe_child(out_dir, filename, label="golden report filename")
    with io.open(md, "w", encoding="utf-8") as f:
        f.write(body)
    return md


def main() -> int:
    ap = argparse.ArgumentParser(description="全章節 golden → 自動版處置報告 md（比對用）")
    ap.add_argument("--event", required=True, help="事件名（資料夾含此字串），如 山陀兒")
    ap.add_argument("--seq", type=int, help="單一報次")
    ap.add_argument("--all", action="store_true", help="產所有報次（依報次總表）")
    args = ap.parse_args()

    if args.all:
        xlsx = _find_golden(args.event)
        wb = load_workbook(xlsx, data_only=True)
        seqs = sorted({r["seq"] for r in _rows(wb, "報次總表") if r.get("seq") is not None})
    elif args.seq is not None:
        seqs = [args.seq]
    else:
        ap.error("需指定 --seq N 或 --all")

    for s in seqs:
        md = generate(args.event, s)
        sys.stderr.write(f"[seq {s}] {md}\n")
    sys.stderr.write(f"完成 {len(seqs)} 報。\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
