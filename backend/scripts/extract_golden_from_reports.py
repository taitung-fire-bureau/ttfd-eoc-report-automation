# -*- coding: utf-8 -*-
"""從山陀兒 35 份處置報告 .docx 自動擷取，填入黃金資料集 18 分頁（Phase B step 2）。

認表策略：表格在不同報次的「索引」會位移（第一報 18 表、第九報 19 表），
所以一律用「表頭關鍵字」尋表，不依賴固定 index。

欄位定義複用 build_golden_template.SHEETS，確保與手做模板一致。
散文章節（報次總表標題列、即時訊息、交通災情）採 best-effort 段落擷取。

輸出獨立檔 _golden/山陀兒_golden_auto.xlsx（不覆蓋手做的 山陀兒_golden.xlsx，便於人工對照）。

用法：
    python -m backend.scripts.extract_golden_from_reports            # 預設抽第 1、9、20 報
    python -m backend.scripts.extract_golden_from_reports 1 2 3 9    # 指定報次
    python -m backend.scripts.extract_golden_from_reports all        # 全部 35 報
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

from docx import Document
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from backend.scripts.build_golden_template import SHEETS

ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT / "歷年處置報告_依事件" / "2024-09_山陀兒"
OUT = SRC_DIR / "_golden" / "山陀兒_golden_auto.xlsx"

HDR_FILL = PatternFill("solid", fgColor="1F4E78")
HDR_FONT = Font(color="FFFFFF", bold=True)

# 來源檔名：extract_report 設定、x_report_summary 取用（避免在 python-docx Document 動態掛屬性）
_SRC_NAME: str = ""

# ---------- 中文數字 ↔ 報次 ----------
_CN = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
       "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def cn2int(s: str) -> int:
    """支援 1~35（一、十、十一、二十、三十五…）。"""
    s = s.strip()
    if s == "十":
        return 10
    if "十" in s:
        a, _, b = s.partition("十")
        return (_CN.get(a, 1) if a else 1) * 10 + (_CN.get(b, 0) if b else 0)
    return _CN.get(s, 0)


def discover_reports() -> dict[int, Path]:
    """掃描事件夾，回傳 {報次: docx 路徑}，只取處置報告（排除會議紀錄）。"""
    out: dict[int, Path] = {}
    for p in SRC_DIR.glob("*.docx"):
        if "處置報告" not in p.name or "會報" in p.name:
            continue
        m = re.search(r"第(.+?)報", p.name)
        if not m:
            continue
        seq = cn2int(m.group(1))
        if seq:
            out[seq] = p
    return out


# ---------- 表格工具 ----------
def cell(table, r: int, c: int) -> str:
    try:
        return table.rows[r].cells[c].text.strip().replace("\n", " ")
    except IndexError:
        return ""


def header_text(table, nrows: int = 3) -> str:
    """前幾列所有 cell 串成一段，供關鍵字認表。"""
    out: list[str] = []
    for r in range(min(nrows, len(table.rows))):
        out.extend(cell(table, r, c) for c in range(len(table.columns)))
    return " ".join(out)


def find_table(doc, *keywords, exclude=()):
    """回傳第一個表頭含全部 keywords、且不含任何 exclude 字串的表格。"""
    for t in doc.tables:
        ht = header_text(t)
        if all(k in ht for k in keywords) and not any(x in ht for x in exclude):
            return t
    return None


def to_int(s: str):
    """純數字字串轉 int/float，否則回傳原字串去空白（空字串照舊）。"""
    s = (s or "").strip()
    if s == "":
        return ""
    s2 = s.replace(",", "")  # 去千分位（如 1,566）
    if re.fullmatch(r"-?\d+(?:\.\d+)?", s2):
        f = float(s2)
        return int(f) if f.is_integer() else f
    return s


# ---------- 段落工具 ----------
def para_after_label(paras, label: str) -> str:
    """找到含 label 的段落，回傳冒號（全/半形）之後的文字。"""
    for p in paras:
        if label in p:
            tail = re.split(r"[：:]", p, maxsplit=1)
            if len(tail) > 1 and tail[1].strip():
                return tail[1].strip()
    return ""


# 編號小標（一、二、…）與章節標題（壹、貳、…）—— 用來界定「label 後的內容區塊」邊界
_NUM_HEAD = re.compile(r"^[一二三四五六七八九十]+\s*[、\.]")
_SEC_HEAD = re.compile(r"^[壹貳參肆伍陸柒捌玖拾]")


def block_after_label(paras, label: str) -> str:
    """找含 label 的段落：冒號後若有內容直接回傳；否則收集後續段落，
    直到遇到下一個編號小標（一、二、）或章節標題（壹、貳、）為止。

    用於「二、電力、民生用水、電信災情：」「七、疏散收容人數：」這類
    標題與內容分行的欄位（para_after_label 會回空字串）。
    """
    for i, p in enumerate(paras):
        if label not in p:
            continue
        tail = re.split(r"[：:]", p, maxsplit=1)
        if len(tail) > 1 and tail[1].strip():
            return tail[1].strip()
        buf = []
        for q in paras[i + 1:]:
            if _NUM_HEAD.match(q) or _SEC_HEAD.match(q):
                break
            buf.append(q)
        return " ".join(buf).strip()
    return ""


# ================= 各分頁擷取 =================
def _case_remark(paras):
    """貳.案件管制表下方的自由長文（摘要 + 貨輪處置紀實）。

    案件管制在各報有三種在地寫法，故雙來源擷取後合併去重：
      A. 摘要/inline 區塊：以「備註…」開頭，或同段含案件管制摘要訊號
         「(未/已)結案N件(詳[如]附件)」(seq21/27-30)；自起點抓到
         「重要即時訊息／參／災害基本資料」止。
      B. 貨輪處置紀實區塊：標題含「貨輪…處置情形/BLUE LAGOON」+ 後續連續
         「N、…」編號項。後期報(seq31-35)摘要落在表格儲存格、不在 paras，
         A 段抓不到，靠 B 段補回貨輪紀實，避免貳章整段假空。
    純表頭「一、案件管制（…EMIC…）」不含「結案/附件」故不誤觸發中段表格報。
    """
    blocks = []
    # --- A. 摘要 / inline 區塊 ---
    start = None
    for i, p in enumerate(paras):
        is_remark = p.startswith("備註") and ("案件" in p or "貨輪" in p or re.search(r"\d{6,}", p))
        is_summary = (("案件管制" in p and ("結案" in p or "附件" in p))
                      or ("結案" in p and "附件" in p))
        if is_remark or is_summary:
            start = i
            break
    if start is not None:
        blk = []
        for p in paras[start:]:
            if "重要即時訊息" in p or re.match(r"^參[、，]", p) or "災害基本資料" in p:
                break
            blk.append(p)
        if blk:
            blocks.append("\n".join(blk))

    # --- B. 貨輪處置紀實區塊（標題 + 連續編號項，邊界明確不外溢）---
    vh = next((i for i, p in enumerate(paras)
               if "貨輪" in p and ("處置情形" in p or "BLUE" in p.upper())), None)
    if vh is not None:
        vblk = [paras[vh]]
        for p in paras[vh + 1:]:
            if re.match(r"^\d+、", p):
                vblk.append(p)
            else:
                break
        vtext = "\n".join(vblk)
        # A 段已含此貨輪紀實(seq27-30 inline 摘要後接紀實)則不重複
        if not any(paras[vh] in b for b in blocks):
            blocks.append(vtext)

    return "\n".join(b for b in blocks if b.strip())


def x_report_summary(seq, paras, doc):
    cn = next((re.search(r"(第.+?報)", p).group(1) for p in paras[:2]
               if re.search(r"(第.+?報)", p)), f"第{seq}報")
    disaster_summary = next((paras[i + 1] for i, p in enumerate(paras) if "災情簡要" in p
                and i + 1 < len(paras)), "")
    eoc_opening = next((re.split(r"[：:]", p, maxsplit=1)[-1].strip() for p in paras
                if "災害應變中心於" in p and "開設" in p), "")
    office_status = para_after_label(paras, "上班、上課情形")
    alert_status = next((p for p in paras if "劃定本縣" in p), "")
    # 電力/傷亡/疏散收容 在人工版多為「標題：」後另起段落（非同行冒號後）→ 用 block_after_label
    power_status = block_after_label(paras, "電力、民生用水、電信災情")
    casualties = (block_after_label(paras, "人命傷亡情形") or block_after_label(paras, "人員傷亡")
            or block_after_label(paras, "人名傷亡情形"))
    river_status = block_after_label(paras, "河川水位")
    shelter_status = block_after_label(paras, "疏散收容人數")
    case_remarks = _case_remark(paras)
    return [[seq, cn, para_after_label(paras, "統計截止時間"),
             para_after_label(paras, "彙整時間"), disaster_summary, eoc_opening, office_status,
             power_status, casualties, alert_status, river_status, "", shelter_status, "", case_remarks, _SRC_NAME]]


def x_case_control(seq, paras, doc):
    t = find_table(doc, "案件編號", "災情類別")
    rows = []
    if t:
        for r in range(1, len(t.rows)):
            num = cell(t, r, 0)
            if not num:
                continue
            rows.append([seq, num, cell(t, r, 1), "", cell(t, r, 2), cell(t, r, 3)])
    return rows


def x_live_messages(seq, paras, doc):
    rows, grab = [], False
    for p in paras:
        if "重要即時訊息" in p:
            grab = True
            continue
        if grab:
            if re.match(r"^參", p) or "災害基本資料" in p:
                break
            rows.append([seq, p])
    return rows


def x_rainfall(seq, paras, doc):
    t = find_table(doc, "降雨標準") or find_table(doc, "雨量(毫米)")
    rows = []
    if t:
        is24 = "24小時" in header_text(t, 2)
        for r in range(1, len(t.rows)):
            town = cell(t, r, 0)
            if not town or town == "地區":
                continue
            level = cell(t, r, 1)
            val = to_int(cell(t, r, 2))
            # 欄位：seq,township,station_name,rainfall_1hr,rainfall_3hr,rainfall_24hr,雨量值,降雨分級
            if is24:
                rows.append([seq, town, "", "", "", val, "", level])
            else:
                rows.append([seq, town, "", "", "", "", val, level])
    return rows


def x_wind_speed(seq, paras, doc):
    t = find_table(doc, "平均風力或陣風")
    rows = []
    if t:
        for r in range(1, len(t.rows)):
            town = cell(t, r, 0)
            if not town or town == "地區":
                continue
            txt = cell(t, r, 1)
            avg = re.search(r"平均風力(\d+)", txt)
            gust = re.search(r"陣風(\d+)", txt)
            rows.append([seq, town, "",
                         to_int(avg.group(1)) if avg else "",
                         to_int(gust.group(1)) if gust else "", ""])
    return rows


def x_river_level(seq, paras, doc):
    t = find_table(doc, "河川名稱", "水位站名稱")
    rows = []
    if t:
        for r in range(1, len(t.rows)):
            name = cell(t, r, 0)
            if not name or name == "河川名稱":
                continue
            rows.append([seq, name, cell(t, r, 1),
                         to_int(cell(t, r, 2)), to_int(cell(t, r, 3))])
    return rows


def x_flooding(seq, paras, doc):
    t = find_table(doc, "具體淹水地點")
    rows = []
    if t:
        for r in range(2, len(t.rows)):  # 前兩列是雙層表頭
            town = cell(t, r, 0)
            if not town:
                continue
            rows.append([seq, town, cell(t, r, 1), cell(t, r, 2),
                         cell(t, r, 3), cell(t, r, 4), cell(t, r, 5),
                         cell(t, r, 6), ""])
    return rows


def x_water_facilities(seq, paras, doc):
    t = find_table(doc, "設施名稱", "損壞情形")
    rows = []
    if t:
        for r in range(1, len(t.rows)):
            unit, sname = cell(t, r, 0), cell(t, r, 1)
            if not (unit or sname):
                continue
            rows.append([seq, unit, sname, cell(t, r, 2), cell(t, r, 3),
                         cell(t, r, 4), cell(t, r, 5), cell(t, r, 6)])
    return rows


def x_eoc_activation(seq, paras, doc):
    t = find_table(doc, "類別", "成立數")
    rows = []
    if t:
        for r in range(1, len(t.rows)):
            cat = cell(t, r, 0)
            if not cat:
                continue
            rows.append([seq, cat, to_int(cell(t, r, 1)), cell(t, r, 2)])
    return rows


def _debris_flow(seq, doc, color_kw, color_name):
    """逐鄉鎮市擷取土石流警戒（村里明細 + 數量）；表格前兩列為表頭、末列為合計，皆略過。

    欄位：seq, 警戒色, 鄉鎮市, 村里, 數量。無警戒則回單列「未發布」。
    """
    t = find_table(doc, color_kw)
    rows = []
    if not t:
        return rows
    for r in range(len(t.rows)):
        town = cell(t, r, 0)
        # 略過：空列、表頭（含警戒色字串或「鄉鎮」）、合計列
        if not town or color_name in town or "警戒" in town or "鄉鎮" in town or "合計" in town:
            continue
        village = cell(t, r, 1)
        qty = to_int(cell(t, r, 2))
        rows.append([seq, color_name, town, village, qty])
    if not rows:
        rows.append([seq, color_name, "未發布", "", 0])
    return rows


def x_debris_flow_alert(seq, paras, doc):
    return _debris_flow(seq, doc, "已發布黃色警戒", "黃色") + \
        _debris_flow(seq, doc, "已發布紅色警戒", "紅色")


def x_mountain_contact(seq, paras, doc):
    t = find_table(doc, "入山民眾")
    if not t:
        return []
    for r in range(len(t.rows)):
        if "件次" in cell(t, r, 0):
            data_r = r + 1
            if data_r < len(t.rows):
                vals = [to_int(cell(t, data_r, c)) for c in range(12)]
                return [[seq, *vals]]
    return []


def x_evacuation(seq, paras, doc):
    t = find_table(doc, "預計撤", "收容處所")
    rows = []
    if t:
        for r in range(1, len(t.rows)):
            town = cell(t, r, 0)
            if not town or town == "鄉鎮市":
                continue
            rows.append([seq, town, cell(t, r, 1), cell(t, r, 2),
                         to_int(cell(t, r, 3)), to_int(cell(t, r, 4)),
                         to_int(cell(t, r, 5)), cell(t, r, 6),
                         cell(t, r, 7), cell(t, r, 8)])
    return rows


def x_sheltering(seq, paras, doc):
    t = find_table(doc, "收容場所", "聯絡電話")
    rows = []
    if t:
        # 表頭兩列：累計收容人數群組 = 合計/男/女（idx 8,9,10）
        for r in range(2, len(t.rows)):
            place = cell(t, r, 2)
            town = cell(t, r, 1)
            if not (place or town):
                continue
            rows.append([seq, cell(t, r, 0), town, place,
                         cell(t, r, 3), cell(t, r, 4),
                         to_int(cell(t, r, 9)), to_int(cell(t, r, 10)),
                         to_int(cell(t, r, 8)),
                         cell(t, r, 14), cell(t, r, 15)])
    return rows


def x_casualties(seq, paras, doc):
    t = find_table(doc, "死亡（人）")
    rows = []
    if t:
        for r in range(1, len(t.rows)):
            area = cell(t, r, 0)
            if not area:
                continue
            rows.append([seq, area, to_int(cell(t, r, 1)),
                         to_int(cell(t, r, 2)), to_int(cell(t, r, 3)),
                         cell(t, r, 4)])
    return rows


def x_lifelines(seq, paras, doc):
    t = find_table(doc, "尚待修復")
    rows = []
    if t:
        for r in range(1, len(t.rows)):
            unit = cell(t, r, 0)
            if not unit:
                continue
            rows.append([seq, unit, "", to_int(cell(t, r, 3)),
                         to_int(cell(t, r, 5)), to_int(cell(t, r, 6)),
                         cell(t, r, 7)])
    return rows


_TRAFFIC_CATS = ("道路", "公路", "鐵路", "船舶", "航空", "客運")
# 壹.六 大眾運輸子標題：「一、鐵路：」「五、公路：」這類「中文數字、＋類別」
_TRAFFIC_HEAD_16 = re.compile(r"^[一二三四五六七八九十]+\s*[、\.]\s*(鐵路|船舶|航空|客運|公路)")
# 陸.三 交通災情狀況子標題：「道路(建設處)：」「道路(交通部公路局…)：」
_TRAFFIC_HEAD_63 = re.compile(r"^道路\s*[（(](.+?)[)）]")
# 壹.六 扁平阿拉伯清單（第1報）：子項為「1.臺東-綠島船班：…」無運具標籤
_TRAFFIC_ITEM_EARLY = re.compile(r"^\d+\s*[、\.]\s*(.+)")
# 壹.六 類別標題（格式B：第1~20報未用「一、運具：」者）。一律限定「已知運具關鍵字」，
# 避免把巢狀子項（如「(一) 對號列車…：」「1. 下行班次：」）誤判成新類別而爆量。
_TRAFFIC_CAT_PAREN = re.compile(  # 「(二)鐵路：」「(五)客運：普悠瑪…」括號中文數字 + 運具
    r"^[（(][一二三四五六七八九十]+[)）]\s*(道路|公路|鐵路|船舶|航空|客運)\s*[：:](.*)")
_TRAFFIC_CAT_NUM = re.compile(  # 「3.航空：」「4.客運：…」阿拉伯數字 + 運具
    r"^\d+\s*[、\.]\s*(道路|公路|鐵路|船舶|航空|客運)\s*[：:](.*)")
_TRAFFIC_CAT_BARE = re.compile(  # 裸標籤「鐵路：」「道路(建設處)：」「公路：197縣道…」
    r"^(道路|公路|鐵路|船舶|航空|客運)\s*(?:[（(].*?[)）])?\s*[：:](.*)")


def _traffic_cat(p: str):
    """壹.六 格式B：判斷該行是否為運具類別標題。

    是 → 回 (類別, 同行冒號後內容)；否 → None。只認已知運具關鍵字，
    巢狀子項（對號列車/下行班次…）一律當前一類別的內文，不另起類別。
    """
    for rx in (_TRAFFIC_CAT_PAREN, _TRAFFIC_CAT_NUM, _TRAFFIC_CAT_BARE):
        m = rx.match(p)
        if m:
            return m.group(1), m.group(2).strip()
    return None


def _route_16(cat: str) -> str:
    """壹.六 來源的道路/公路加註「（大眾運輸）」，避免 build_state 誤路由到陸.三道路表。"""
    return f"{cat}（大眾運輸）" if cat in ("道路", "公路") else cat


def x_traffic_disruption(seq, paras, doc):
    """擷取兩處交通內容（best-effort，依子標題切塊）：

    - 壹.六 交通狀況（大眾運輸）：鐵路/船舶/航空/客運/公路 → 類別=該運具、來源單位空。
    - 陸.三 交通災情狀況：道路（建設處/公路局/原民處…）→ 類別=道路、來源單位=括號內單位。

    build_state 會把 類別∈(道路,公路) 路由到陸.三表，其餘到壹.六。
    """
    rows = []

    # ── 壹.六 交通狀況（大眾運輸）── 先收集區塊行（交通狀況 ~ 疏散收容/貳）
    region, grab = [], False
    for p in paras:
        if not grab:
            if "交通狀況" in p:
                grab = True
            continue
        if "疏散收容人數" in p or re.match(r"^貳", p):
            break
        # 段內換行轉空白：部分報次把整個運具區塊（鐵路：…1、…2、…）塞進同一段，
        # 行式正則的 (.*) 會在首個 \n 截斷而漏抓；composer 渲染本就 \n→空白，故不影響格式A輸出。
        region.append(p.replace("\n", " "))

    if any(_TRAFFIC_HEAD_16.match(p) for p in region):
        # 格式A：中文數字運具子標題「一、鐵路：」「五、公路：」（如第21報）。
        # 維持既有邏輯不動 → 已驗證報次零退化（公路仍照舊走陸.三表）。
        cat, buf = None, []
        for p in region:
            m = _TRAFFIC_HEAD_16.match(p)
            if m:
                if cat and buf:
                    rows.append([seq, cat, " ".join(buf).strip(), ""])
                cat, buf = m.group(1), []
                tail = re.split(r"[：:]", p, maxsplit=1)
                if len(tail) > 1 and tail[1].strip():
                    buf.append(tail[1].strip())
            elif cat:
                buf.append(p)
        if cat and buf:
            rows.append([seq, cat, " ".join(buf).strip(), ""])
    else:
        # 格式B：裸運具標籤/(括號中文數字)/扁平阿拉伯清單（第1~20報多屬此類）。
        # 類別驅動：運具標題起新類別、其餘行併入內文 → 每類別一列（巢狀子項不爆量）。
        # 道路/公路經 _route_16 加註「（大眾運輸）」留在壹.六，與陸.三道路表分流不重複。
        def _norm(s: str) -> str:  # 收斂段內縮排造成的多重空白（\n→空白後常見）
            return re.sub(r"\s+", " ", s).strip()

        cat, buf = None, []
        for p in region:
            hdr = _traffic_cat(p)
            if hdr:
                if cat is not None:
                    rows.append([seq, _route_16(cat), _norm(" ".join(buf)), ""])
                cat, buf = hdr[0], ([hdr[1]] if hdr[1] else [])
            elif cat is not None:
                buf.append(p)
            else:
                # 尚無類別（如第1報純扁平清單）→ 阿拉伯數字編號逐條成列、類別留空
                me = _TRAFFIC_ITEM_EARLY.match(p)
                if me:
                    rows.append([seq, "", _norm(me.group(1)), ""])
        if cat is not None:
            rows.append([seq, _route_16(cat), _norm(" ".join(buf)), ""])

    # ── 陸.三 交通災情狀況（道路）──
    grab, source, buf = False, None, []
    for p in paras:
        if not grab:
            if "交通災情狀況" in p:
                grab = True
            continue
        if re.match(r"^柒", p) or "出動救災" in p:
            break
        m = _TRAFFIC_HEAD_63.match(p)
        if m:
            if source is not None and buf:
                rows.append([seq, "道路", " ".join(buf).strip(), source])
            source, buf = m.group(1), []
        elif source is not None:
            buf.append(p)
    if source is not None and buf:
        rows.append([seq, "道路", " ".join(buf).strip(), source])

    return rows


def x_dispatch_equipment(seq, paras, doc):
    t = find_table(doc, "受困人數", "出動救災人員裝備")
    rows = []
    if t:
        for r in range(3, len(t.rows)):  # r0~r2 為三層表頭
            town = cell(t, r, 0)
            if not town or town == "鄉鎮市":
                continue
            other = cell(t, r, 18)
            # 海巡欄兩種格式：
            #   早期報：col18 為「其他」自由文字「海巡(8)人、海巡(4)車」（含全/半形括號）。
            #   後期報（約第16報起）：海巡改成獨立數字欄 col18=人、col19=車（純數字）。
            hp = re.search(r"海巡[（(](\d+)[）)]人", other)
            hv = re.search(r"海巡[（(](\d+)[）)]車", other)
            haixun_p = to_int(hp.group(1)) if hp else (to_int(other) if other.isdigit() else "")
            col19 = cell(t, r, 19)
            haixun_v = to_int(hv.group(1)) if hv else (to_int(col19) if col19.isdigit() else "")
            rows.append([seq, town,
                         to_int(cell(t, r, 1)), to_int(cell(t, r, 2)),
                         to_int(cell(t, r, 3)),
                         to_int(cell(t, r, 4)), to_int(cell(t, r, 5)),
                         to_int(cell(t, r, 6)), to_int(cell(t, r, 7)),
                         to_int(cell(t, r, 8)), to_int(cell(t, r, 9)),
                         to_int(cell(t, r, 10)), to_int(cell(t, r, 11)),
                         to_int(cell(t, r, 12)), to_int(cell(t, r, 13)),
                         to_int(cell(t, r, 14)), to_int(cell(t, r, 15)),
                         to_int(cell(t, r, 16)), to_int(cell(t, r, 17)),
                         haixun_p, haixun_v])
    return rows


EXTRACTORS = {
    "報次總表": x_report_summary, "案件管制": x_case_control, "即時訊息": x_live_messages,
    "雨量": x_rainfall, "風速": x_wind_speed, "河川水位": x_river_level, "淹水": x_flooding,
    "水利設施": x_water_facilities, "應變開設": x_eoc_activation, "土石流警戒": x_debris_flow_alert,
    "登山聯繫": x_mountain_contact, "撤離": x_evacuation, "收容": x_sheltering, "人命傷亡": x_casualties,
    "維生管線": x_lifelines, "交通災情": x_traffic_disruption, "出動裝備": x_dispatch_equipment,
}


def extract_report(seq: int, path: Path) -> dict[str, list]:
    global _SRC_NAME
    doc = Document(str(path))
    paras = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
    _SRC_NAME = path.name  # 供 報次總表 來源檔名欄
    result = {}
    for sheet, fn in EXTRACTORS.items():
        try:
            result[sheet] = fn(seq, paras, doc)
        except Exception as e:  # 單分頁失敗不影響其他
            print(f"  ! {sheet} (第{seq}報) 擷取失敗: {e}")
            result[sheet] = []
    return result


def main(argv: list[str]) -> int:
    reports = discover_reports()
    if not reports:
        print("找不到任何處置報告 .docx")
        return 1

    args = argv[1:] or ["1", "9", "20"]
    if args == ["all"]:
        seqs = sorted(reports)
    else:
        seqs = [int(a) for a in args]

    missing = [s for s in seqs if s not in reports]
    if missing:
        print(f"⚠️ 缺報次（無對應檔）: {missing}")
    seqs = [s for s in seqs if s in reports]
    print(f"擷取報次: {seqs}")

    agg: dict[str, list] = {name: [] for name in SHEETS}
    for seq in seqs:
        print(f"→ 第{seq}報  {reports[seq].name}")
        data = extract_report(seq, reports[seq])
        for sheet, rows in data.items():
            agg[sheet].extend(rows)
            print(f"    {sheet}: {len(rows)} 列")

    wb = Workbook()
    wb.remove(wb.active)
    for name, (_tier, cols, _rows, _c) in SHEETS.items():
        ws = wb.create_sheet(name)
        ws.append(cols)
        for c in range(1, len(cols) + 1):
            hc = ws.cell(row=1, column=c)
            hc.fill = HDR_FILL
            hc.font = HDR_FONT
            hc.alignment = Alignment(horizontal="center")
        for row in agg.get(name, []):
            ws.append(row)
        ws.freeze_panes = "A2"
        for col in ws.columns:
            w = max((len(str(c.value)) for c in col if c.value), default=10)
            ws.column_dimensions[col[0].column_letter].width = min(max(w + 2, 8), 50)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    wb.save(OUT)
    print("\nSAVED:", OUT)
    print("Sheets:", len(wb.sheetnames))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
