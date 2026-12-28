# -*- coding: utf-8 -*-
"""建立山陀兒黃金資料集 Excel「全章節版」模板（Phase A v2）。

17 分頁對應處置報告壹~捌全部章節，欄位對照實抽的第一報真實表格結構。
以第一報跨分頁實填為範例。輸出覆蓋 _golden/山陀兒_golden.xlsx（gitignore 內）。

用法： python -m backend.scripts.build_golden_template
"""
from __future__ import annotations

from pathlib import Path

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill

ROOT = Path(__file__).resolve().parents[2]
OUT_DIR = ROOT / "歷年處置報告_依事件" / "2024-09_山陀兒" / "_golden"
OUT = OUT_DIR / "山陀兒_golden.xlsx"

HDR_FILL = PatternFill("solid", fgColor="1F4E78")
HDR_FONT = Font(color="FFFFFF", bold=True)
T1_FILL = PatternFill("solid", fgColor="E2EFDA")  # Tier1 綠
T2_FILL = PatternFill("solid", fgColor="FCE4D6")  # Tier2 橘


def rescue_row(town, police_p, police_v):
    """出動裝備列：只填警察人/車，其餘 0。"""
    return [1, town, 0, 0, 0, 0, 0, 0, 0, 0, 0, police_p, police_v, 0, 0, 0, 0, 0, 0, 0, 0]


SHEETS: dict[str, tuple[int, list[str], list[list], dict[str, str]]] = {
    "報次總表": (
        1,
        ["seq", "報次中文", "統計截止時間", "彙整時間", "災情簡要敘述", "應變中心開設狀況",
         "上班上課情形", "電力民生用水電信", "人員傷亡情形", "警戒區域劃設", "河川水位概況",
         "滯留人數", "疏散收容概況", "漁工安置概況", "案件備註", "來源檔名"],
        [[1, "第一報", "113/09/29 23:00", "113/09/30 00:00",
          "依中央氣象局預報，本縣蘭嶼鄉平均風力及陣風已達停班停課標準，明日(9/30)停止上班上課，其餘鄉鎮市正常。",
          "本縣災害應變中心於113年09月29日22時00分二級開設",
          "本縣蘭嶼鄉明日(9/30)停止上班、停止上課，其餘鄉鎮市正常上班上課。",
          "(尚無資料)", "無",
          "因應災害防救需要，劃定向陽山區至大武山區、各河川溪流水域、長濱至大武暨蘭嶼綠島沿線海岸漁港為限制/禁止進入範圍，嚴禁登山健行溯溪戲水觀潮垂釣捕魚。",
          "正常", "綠島滯留旅客994位、蘭嶼9位", "無", "", "",
          "山陀兒颱風處置報告內容(第一報-00時).docx"]],
        {"seq": "報次數字，第一報=1",
         "彙整時間": "民國格式；回溯產報會用此值取代 now()",
         "上班上課情形": "composer 會讀此欄（Tier1）",
         "警戒區域劃設": "Tier2：composer 尚未渲染，僅作 ground truth"},
    ),
    "案件管制": (
        1,
        ["seq", "案件編號", "災情類別", "處理單位", "處理情形", "備註"],
        [[1, "102024058198090", "路樹災情-路樹倒塌", "臺東市公所", "臺東市公所處理中", ""]],
        {"災情類別": "對齊 report_composer 路由用；不在路由表者落入案件管制"},
    ),
    "即時訊息": (
        1,
        ["seq", "訊息內容"],
        [],
        {},
    ),
    "雨量": (
        1,
        ["seq", "township", "station_name", "rainfall_1hr", "rainfall_3hr", "rainfall_24hr", "雨量值", "降雨分級"],
        [[1, "蘭嶼鄉", "", "", "", "", 111, "大雨"],
         [1, "成功鎮", "", "", "", "", 95.5, "大雨"],
         [1, "長濱鄉", "", "", "", "", 82, "大雨"]],
        {"雨量值": "人工版單一雨量值；轉換時若 rainfall_24hr 空則用此值（Tier1）",
         "rainfall_24hr": "24小時累積(mm)，有分時資料才填"},
    ),
    "風速": (
        1,
        ["seq", "township", "station_name", "平均風力級", "陣風級", "wind_direction"],
        [[1, "成功鎮", "", 4, 6, ""],
         [1, "蘭嶼鄉", "", 7, 10, ""],
         [1, "大武鄉", "", 4, 7, ""],
         [1, "太麻里鄉", "", 3, 6, ""],
         [1, "綠島鄉", "", 6, "", ""]],
        {"平均風力級": "蒲福風級(非m/s)；轉換器以中點換算成 m/s 餵 composer（Tier1）"},
    ),
    "河川水位": (
        1,
        ["seq", "河川名稱", "水位站名稱", "警戒值", "最高水位"],
        [[1, "太平溪", "太平橋", 88.4, 86.07]],
        {},
    ),
    "淹水": (
        2,
        ["seq", "鄉鎮市", "淹水地點", "開始淹水時間", "最長m", "最寬m", "最深cm", "消退時間", "備註"],
        [],
        {},
    ),
    "水利設施": (
        2,
        ["seq", "單位別", "設施名稱", "設施地點", "損壞情形", "發生時間", "修復時間", "備註"],
        [],
        {},
    ),
    "應變開設": (
        2,
        ["seq", "類別", "成立數", "鄉鎮市名稱"],
        [[1, "一級開設", 0, ""],
         [1, "二級開設", 0, ""],
         [1, "三級常設(未開設)", 1, "池上鄉"]],
        {},
    ),
    "土石流警戒": (
        2,
        ["seq", "警戒色", "鄉鎮市", "村里", "數量"],
        [[1, "黃色", "未發布", "", 0],
         [1, "紅色", "未發布", "", 0]],
        {},
    ),
    "登山聯繫": (
        2,
        ["seq", "未上山件次", "未上山人數", "已入山件次", "已入山人數", "已下山件次", "已下山人數",
         "正下山件次", "正下山人數", "就地避難件次", "就地避難人數", "尚未聯繫件次", "尚未聯繫人數"],
        [[1, 36, 137, 0, 0, 32, 182, 0, 0, 0, 0, 0, 0]],
        {},
    ),
    "撤離": (
        1,
        ["seq", "鄉鎮市", "村里", "地點", "預計撤離", "實際撤離", "累計撤離", "撤離時間", "收容處所", "備註"],
        [],
        {},
    ),
    "收容": (
        1,
        ["seq", "編號", "鄉鎮市", "收容場所", "開設起", "開設迄", "收容男", "收容女", "收容合計", "聯絡人", "聯絡電話"],
        [],
        {},
    ),
    "人命傷亡": (
        1,
        ["seq", "鄉鎮市別", "死亡", "失蹤", "受傷", "備註"],
        [[1, "合計", 0, 0, 0, ""]],
        {},
    ),
    "維生管線": (
        1,
        ["seq", "單位別", "項目", "影響數目", "搶修完成", "尚待修復", "備註"],
        [[1, "電力", "", 0, 0, 0, "尚無資料"],
         [1, "自來水", "", 0, 0, 0, "供水正常"],
         [1, "電信(市話)", "", 0, 0, 0, "尚無資料"]],
        {},
    ),
    "交通災情": (
        1,
        ["seq", "類別", "內容", "來源單位"],
        [[1, "船舶", "臺東-綠島船班9/28中午後至9/30全部取消，10/1再視風浪決定；綠島滯留旅客994位。", "交觀處"],
         [1, "船舶", "臺東-蘭嶼船班9/29、9/30全部取消；蘭嶼滯留旅客9位。", "交觀處"],
         [1, "鐵路", "鐵、公路部分目前正常行駛。", "台東工務段"],
         [1, "航空", "航空運輸目前正常（航空公司隨風力隨時取消航班）。", "交觀處"],
         [1, "客運", "客運目前正常行駛，停駛條件以發布停班停課時間為主。", "交觀處"]],
        {"類別": "道路/鐵路/船舶/航空/客運"},
    ),
    "出動裝備": (
        2,
        ["seq", "鄉鎮市", "受困人數", "搶救人數", "送水次",
         "消防人", "消防車", "義消人", "義消車", "民間人", "民間車", "警察人", "警察車",
         "義警人", "義警車", "民防人", "民防車", "國軍人", "國軍車", "海巡人", "海巡車"],
        [rescue_row("臺東市", 78, 37), rescue_row("關山鎮", 15, 7), rescue_row("成功鎮", 17, 9),
         rescue_row("卑南鄉", 34, 16), rescue_row("鹿野鄉", 13, 6), rescue_row("池上鄉", 14, 6),
         rescue_row("東河鄉", 9, 7)],
        {},
    ),
}

TIER_DESC = {1: "Tier1（composer 會渲染，填了 AI 版立即反映、可直接比對）",
             2: "Tier2（capture-only，composer 尚未渲染；填了僅作 ground truth / 供 report-diff 標記）"}


def style_header(ws, ncols, tier):
    fill = T1_FILL if tier == 1 else T2_FILL
    for c in range(1, ncols + 1):
        cell = ws.cell(row=1, column=c)
        cell.fill = HDR_FILL
        cell.font = HDR_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 20
    ws.insert_rows(1)
    tag = ws.cell(row=1, column=1, value=f"【{ 'Tier1' if tier==1 else 'Tier2' }】{TIER_DESC[tier]}")
    tag.fill = fill
    tag.font = Font(bold=True, size=9)


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    wb = Workbook()

    ws = wb.active
    ws.title = "_說明"
    lines = [
        "山陀兒颱風 黃金資料集（全章節版）— 回溯產報 ground truth",
        "",
        "用途：每報次把人工處置報告各章節整理於此 → replay_generate.py 轉 state → 產 AI 版 → /report-diff 比對。",
        "欄位對齊 backend/services/report_composer.py。空白＝該報該項「無」，不強制填滿。",
        "",
        "【Tier1】填了 AI 版會立即反映、可直接比對：報次總表(彙整時間/上班上課)、案件管制、即時訊息、",
        "        雨量、風速、河川水位、撤離、收容、人命傷亡、維生管線、交通災情。",
        "【Tier2】填了僅作 ground truth（composer 尚未渲染，要 AI 版也產出需後續擴充 composer）：",
        "        報次總表(警戒區域劃設)、淹水、水利設施、應變開設、土石流警戒、登山聯繫、出動裝備。",
        "",
        "分頁一覽：",
    ]
    for name, (tier, cols, _rows, _c) in SHEETS.items():
        lines.append(f"  {name}（Tier{tier}）：{ '、'.join(cols[:6]) }{' …' if len(cols) > 6 else ''}")
    lines += ["", "⚠️ 含未去識別化實際災情資料，置於已 gitignore 資料夾，嚴禁版控。",
              "最後更新：2026-06-06（第一報跨分頁實填為範例，第二報起待填）"]
    for r, line in enumerate(lines, 1):
        ws.cell(row=r, column=1, value=line)
    ws.cell(row=1, column=1).font = Font(bold=True, size=14)
    ws.column_dimensions["A"].width = 110

    for name, (tier, cols, rows, comments) in SHEETS.items():
        ws = wb.create_sheet(name)
        ws.append(cols)
        for i, c in enumerate(cols, 1):
            if c in comments:
                ws.cell(row=1, column=i).comment = Comment(comments[c], "schema")
        for row in rows:
            ws.append(row)
        style_header(ws, len(cols), tier)
        ws.freeze_panes = "A3"
        for col in ws.columns:
            width = max((len(str(c.value)) for c in col if c.value), default=10)
            ws.column_dimensions[col[0].column_letter].width = min(max(width + 2, 8), 50)

    wb.save(OUT)
    print("SAVED:", OUT)
    print("Sheets:", len(wb.sheetnames), wb.sheetnames)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
