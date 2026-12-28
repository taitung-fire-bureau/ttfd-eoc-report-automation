"""把 dashboard 匯出的「Pipeline 過程」JSON 轉成 PDF。

來源：首頁「下載 Pipeline 過程(JSON)」匯出的 `EOC_Pipeline_*.json`。
輸出：同名 .pdf（或自訂第二參數）。

用法：
    .venv/Scripts/python.exe tools/pipeline_to_pdf.py <pipeline.json> [out.pdf]

實作：把 JSON 組成 HTML，用 Playwright 的 headless chromium `page.pdf()` 列印
（chromium 自帶 CJK 字型；Playwright 為 E2E 既有相依，不另裝套件）。
"""
from __future__ import annotations

import html
import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright


def esc(value) -> str:
    return html.escape(str(value)) if value is not None else ""


def table(rows, cols, labels=None):
    labels = labels or cols
    if not rows:
        return "<p class='muted'>（無資料）</p>"
    head = "".join(f"<th>{esc(l)}</th>" for l in labels)
    body = "".join(
        "<tr>" + "".join(f"<td>{esc(r.get(c, ''))}</td>" for c in cols) + "</tr>"
        for r in rows
    )
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def build_html(p: dict) -> str:
    s = p.get("stages", {})
    col = s.get("A1A2_collection", {})
    a3 = s.get("A3_anomaly_audit", {})
    a6 = s.get("A6_human_review", {})
    warns = a3.get("warnings", []) or []

    warn_html = "".join(
        "<div class='warn'>"
        f"<b>{esc(w.get('category'))}</b>"
        f"<span class='tag'>{esc(w.get('severity'))}</span>"
        f"<span class='tag'>{esc(w.get('action'))}</span>"
        f"<div>{esc(w.get('message'))}</div>"
        f"<div class='muted'>建議：{esc(w.get('suggestion'))}</div>"
        "</div>"
        for w in warns
    ) or "<p class='muted'>無異常警示</p>"

    report = a6.get("reviewedReport") or s.get("A5_draft", {}).get("report") or "（尚未產生處置報告）"

    return f"""<!doctype html><html><head><meta charset='utf-8'><style>
    body{{font-family:'Microsoft JhengHei','Noto Sans CJK TC','PingFang TC',sans-serif;margin:0;color:#111;font-size:12px;line-height:1.5}}
    h1{{font-size:20px;margin:0 0 4px}} h2{{font-size:15px;border-bottom:2px solid #333;padding-bottom:4px;margin:18px 0 8px}}
    h3{{font-size:13px;margin:10px 0 4px;color:#333}}
    table{{border-collapse:collapse;width:100%;margin:4px 0}} th,td{{border:1px solid #aaa;padding:4px 6px;text-align:left;vertical-align:top}}
    th{{background:#eee}} .muted{{color:#777}}
    .warn{{border:1px solid #e0a000;background:#fff8e6;padding:6px 8px;border-radius:6px;margin:5px 0}}
    .tag{{font-size:10px;padding:1px 6px;border-radius:8px;background:#eee;margin-left:6px}}
    pre{{white-space:pre-wrap;word-wrap:break-word;background:#f5f5f5;border:1px solid #ddd;padding:8px;border-radius:6px;font-size:11px}}
    .meta span{{display:inline-block;margin-right:18px;color:#555}}
    </style></head><body>
    <h1>臺東縣 EOC — Pipeline 過程報告</h1>
    <div class='meta'>
      <span>匯出時間：{esc(p.get('exportedAt'))}</span>
      <span>資料來源：{esc(p.get('sourceName'))}</span>
      <span>統計截止：{esc(p.get('statisticsCutoff'))}</span>
    </div>

    <h2>A1 / A2 採集</h2>
    <h3>雨量站點</h3>{table(col.get('rainfall', []), ['name', 'town', 'hr1', 'hr3', 'hr24'], ['測站', '鄉鎮', '1hr', '3hr', '24hr'])}
    <h3>風速站點</h3>{table(col.get('wind', []), ['name', 'town', 'windSpeed', 'windDir', 'gust'], ['測站', '鄉鎮', '風速', '風向', '陣風'])}
    <h3>災情看板</h3>{table(col.get('disasters', []), ['category', 'content', 'department', 'timestamp'], ['分類', '內容', '單位', '時間'])}

    <h2>A3 異常稽核（{len(warns)} 筆警示）</h2>{warn_html}

    <h2>A6 人工審核</h2>
    <p>決策：<b>{esc(a6.get('decision') or '尚未審核')}</b></p>

    <h2>處置報告內容</h2><pre>{esc(report)}</pre>
    </body></html>"""


def main() -> int:
    if len(sys.argv) < 2:
        print("用法：python tools/pipeline_to_pdf.py <pipeline.json> [out.pdf]")
        return 1
    src = Path(sys.argv[1])
    if not src.exists():
        print(f"找不到檔案：{src}")
        return 1
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else src.with_suffix(".pdf")

    data = json.loads(src.read_text(encoding="utf-8"))
    html_str = build_html(data)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, args=["--no-proxy-server"])
        page = browser.new_page()
        page.set_content(html_str, wait_until="load")
        page.pdf(
            path=str(out),
            format="A4",
            print_background=True,
            margin={"top": "1cm", "bottom": "1cm", "left": "1cm", "right": "1cm"},
        )
        browser.close()

    print(f"PDF 已輸出：{out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
