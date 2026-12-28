"""災情看板 DB 匯出（TSV）→ report_composer state 轉換層。

為什麼存在：
    既有 `backend/scripts/replay_generate.py` 從「人工版處置報告抽出的 golden xlsx」回溯產報，
    常因人工版已彙整/漏項而抽取不完整。本模組改以**災情看板資料庫的原始匯出**為來源，
    內容 100% 來自 DB：報次來自 `statusheader`、災情來自 `eventdetail`、天氣來自 `rain`/`wind`，
    組成 `report_composer.compose_markdown()` 吃得下的 state。

設計重點：
    - **不動 agents / composer**：純讀 TSV、組 raw_evidence。
    - 報次原生於 DB：每個 `statusheader`（含 eventheader_id + indate）= 一個報次的時間錨點；
      天氣 rain/wind 以 statusheader_id 串該報快照；eventdetail 以 addtime ≤ 報次時間回放看板狀態。

TSV 格式（mysqldump --tab）：TAB 分隔、每筆一行；欄內換行/Tab/反斜線以 \\n \\t \\\\ escape，
NULL 以字面 'NULL' 表示。
"""
from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from backend.utils.public_errors import public_reason
from backend.isa.primitives import TZ_TAIPEI, now_taipei
from backend.services.source_policy import (
    fallbacks_of,
    is_source_down,
    primary_of,
)

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_EXPORT_DIR = ROOT / "backend" / "data" / "board_export"

# 需要載入的表（其餘表本流程用不到）
_TABLES = (
    "eventheader", "eventtype", "unit", "eventdetail",
    "statusheader", "rain", "wind", "rescue",
    "river", "stoneyellow", "stonered",
    "evacuation", "shelter",
    "casualties", "mountcontact", "fisherman",
    "citycenter", "floodview", "water", "electricity",
)

# 蒲福風級 → 代表 m/s（各級區間中點，餵回 composer 可還原同一風級）。
# 與 backend/scripts/replay_generate._LEVEL_MS 同表。
_LEVEL_MS = {
    0: 0.0, 1: 0.9, 2: 2.5, 3: 4.4, 4: 6.7, 5: 9.4, 6: 12.3,
    7: 15.5, 8: 18.9, 9: 22.6, 10: 26.5, 11: 30.6, 12: 34.0,
}

_HTML_BR = re.compile(r"<br\s*/?>", re.IGNORECASE)
_HTML_TAG = re.compile(r"<[^>]+>")
_WIND_AVG = re.compile(r"平均風力\s*(\d+)")
_WIND_GUST = re.compile(r"陣風\s*(\d+)")


# ── TSV 載入 ────────────────────────────────────────────────────

def _unescape(field: str):
    """還原 mysqldump escape：\\n→換行 \\t→Tab \\\\→\\；字面 'NULL'→None。"""
    if field == "NULL":
        return None
    if "\\" not in field:
        return field
    out: list[str] = []
    it = iter(field)
    for ch in it:
        if ch == "\\":
            nxt = next(it, "")
            out.append({"n": "\n", "t": "\t", "\\": "\\", "0": "\0"}.get(nxt, nxt))
        else:
            out.append(ch)
    return "".join(out)


def load_tables(export_dir: Path | str = DEFAULT_EXPORT_DIR) -> dict[str, list[dict]]:
    """逐表載入為 list[dict]（key=欄名）。資料列換行已 escape，故每實體行即一筆。"""
    export_dir = Path(export_dir)
    tables: dict[str, list[dict]] = {}
    for name in _TABLES:
        path = export_dir / f"{name}.tsv"
        text = path.read_text(encoding="utf-8")
        lines = text.split("\n")
        # 末尾可能有空行
        while lines and lines[-1] == "":
            lines.pop()
        if not lines:
            tables[name] = []
            continue
        headers = lines[0].split("\t")
        rows: list[dict] = []
        for line in lines[1:]:
            cells = line.split("\t")
            rows.append({h: _unescape(c) for h, c in zip(headers, cells, strict=False)})
        tables[name] = rows
    return tables


# ── MySQL 直讀（正式運行即時連看板主機）─────────────────────────
# 與 TSV 路徑並存：未設 EOC_BOARD_DB_URL 且未傳 db_url 時丟 ValueError，
# 呼叫端維持走 load_tables()，既有行為完全不變（同 EOC_RUN_LEDGER 旗標慣例）。

def _parse_db_url(url: str) -> dict:
    """'mysql://db.example.invalid:port/db' → pymysql.connect 參數。帳密支援 URL 編碼（%40 等）。"""
    from urllib.parse import unquote, urlsplit

    u = urlsplit(url)
    if u.scheme not in {"mysql", "mysql+pymysql"}:
        raise ValueError(f"不支援的連線字串 scheme：{u.scheme!r}（預期 mysql://）")
    database = (u.path or "").lstrip("/")
    if not u.hostname or not database:
        raise ValueError("連線字串需含主機與資料庫名，如 mysql://db.example.invalid:13306/dspost")
    return {
        "host": u.hostname,
        "port": u.port or 3306,
        "user": unquote(u.username or ""),
        "password": unquote(u.password or ""),
        "database": database,
    }


def _db_value_to_text(value):
    """DB 原生型別 → 與 TSV 載入同構的 str|None。

    mysqldump -B 的 TSV 全是文字，後續 build_* 都按字串處理；直讀時把
    datetime 還原成 'YYYY-MM-DD HH:MM:SS'、其餘（int/Decimal/date…）str()，
    兩條路徑才會產出完全一致的 state。
    """
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    return str(value)


def load_tables_from_db(db_url: Optional[str] = None, *, only: list[str] | None = None) -> dict[str, list[dict]]:
    """從看板 MySQL 直讀 _TABLES，回傳與 load_tables() 完全同構的結構（值皆 str|None）。

    連線字串取參數，未給則讀環境變數 EOC_BOARD_DB_URL；兩者皆空 → ValueError。
    只發 SELECT（請搭配唯讀資料庫帳號）。
    """
    url = (db_url or os.getenv("EOC_BOARD_DB_URL") or "").strip()
    if not url:
        raise ValueError("未設定 EOC_BOARD_DB_URL（或 --db-url），無法直讀看板資料庫")
    import pymysql  # 延遲匯入：走 TSV 的使用者不需安裝

    cfg = _parse_db_url(url)
    # read/write_timeout：連上後查詢中途 hang 也要有界，才能觸發 failover 而非卡住產報 API
    conn = pymysql.connect(
        charset="utf8mb4", connect_timeout=10, read_timeout=15, write_timeout=15, **cfg
    )
    try:
        tables: dict[str, list[dict]] = {}
        selected_tables = _TABLES if only is None else tuple(only)
        unknown = [name for name in selected_tables if name not in _TABLES]
        if unknown:
            raise ValueError(f"未知看板資料表：{', '.join(unknown)}")
        with conn.cursor() as cur:
            for name in selected_tables:
                cur.execute(f"SELECT * FROM `{name}`")
                cols = [d[0] for d in cur.description]
                tables[name] = [
                    {c: _db_value_to_text(v) for c, v in zip(cols, row, strict=False)}
                    for row in cur.fetchall()
                ]
        return tables
    finally:
        conn.close()


def load_tables_with_fallback(
    db_url: Optional[str] = None,
    export_dir: Path | str = DEFAULT_EXPORT_DIR,
    *,
    only: list[str] | None = None,
) -> tuple[dict[str, list[dict]], dict]:
    """主路徑 DB 直讀，連線類失敗自動退 TSV 備援（明確切換觸發條件）。

    觸發切換的條件（詳見 docs/technical/data_source_failover_spec.md）：
    - pymysql 連線/查詢例外（含 connect_timeout=10 秒逾時、認證失敗、主機不可達）
    - 缺 URL 的 ValueError **不**觸發切換（設定錯誤不是 failover，照 raise）

    回傳 (tables, meta)；meta = {"source_used": "db"|"tsv", "fallback_reason": str|None}。
    備援為匯出時點快照，呼叫端應向使用者標示資料新鮮度。
    """
    import sys  # 延遲匯入慣例同 pymysql

    primary = primary_of("board_tables")
    fallback = fallbacks_of("board_tables")[0]
    try:
        if only is None:
            tables = load_tables_from_db(db_url)
        else:
            tables = load_tables_from_db(db_url, only=only)
        return tables, {"source_used": primary.runtime_id, "fallback_reason": None}
    except ValueError:
        raise
    except Exception as exc:  # pymysql 例外家族（延遲匯入，無法在模組頂層精準列型別）
        if not is_source_down(exc):
            raise
        reason = public_reason(exc)
        print(f"[board_export] 看板 DB 直讀失敗，切換 TSV 備援（{reason}）", file=sys.stderr)
        tables = load_tables(export_dir)
        if only is not None:
            tables = {name: tables[name] for name in only if name in tables}
        return tables, {"source_used": fallback.runtime_id, "fallback_reason": reason}


# ── 查詢輔助 ────────────────────────────────────────────────────

def resolve_event(tables: dict, name: str) -> int:
    """事件名（含關鍵字）→ eventheader.id。多筆相符取 id 最大（最新一場）。"""
    matches = [int(r["id"]) for r in tables["eventheader"] if name in (r.get("title") or "")]
    if not matches:
        raise ValueError(f"找不到事件名含「{name}」的 eventheader")
    return max(matches)


def _to_iso(dt_text: str) -> str:
    """'2024-09-29 22:07:07' → ISO8601(+08:00)；解析失敗回原字串。"""
    try:
        dt = datetime.strptime(dt_text.strip(), "%Y-%m-%d %H:%M:%S")
    except (ValueError, AttributeError):
        return dt_text or ""
    return dt.replace(microsecond=0).isoformat() + "+08:00"


# 報次標題解析：報次號（第N報，N 為中/阿拉伯數字）與排定時段（-HH時）。
# 例：「山陀兒颱風處置報告(第二十一報-15時)」→ 報次 21、時段 15時。
_RE_SEQ = re.compile(r"第\s*([0-9一二三四五六七八九十]+)\s*報")
_RE_HOUR = re.compile(r"報\s*-\s*(\d{1,2})\s*時")
_CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
           "六": 6, "七": 7, "八": 8, "九": 9}
# 同一報次標籤、發布間隔小於此秒數 → 視為承辦重複送單（實測重複列僅相差約 5 秒）。
_DEDUP_GAP_SEC = 600


def _cn_to_int(text: Optional[str]) -> Optional[int]:
    """報次數字（中文 1–99 或阿拉伯）→ int；無法解析回 None。

    「二十一」→21、「十五」→15、「三十」→30、「十」→10、「7」→7。
    """
    text = (text or "").strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    if "十" not in text:
        return _CN_NUM.get(text)
    tens, _, ones = text.partition("十")
    t = _CN_NUM.get(tens, 1) if tens else 1   # 「十X」→ 十位為 1
    o = _CN_NUM.get(ones, 0) if ones else 0   # 「X十」→ 個位為 0
    val = t * 10 + o
    return val if val > 0 else None


def _parse_dt(dt_text: Optional[str]) -> Optional[datetime]:
    """'2024-09-29 22:07:07' → datetime（naive，臺灣本地）；解析失敗回 None。"""
    try:
        return datetime.strptime((dt_text or "").strip(), "%Y-%m-%d %H:%M:%S")
    except (ValueError, AttributeError):
        return None


def _official_slot(base_dt: datetime, hour: int) -> datetime:
    """標題排定時段（HH時）落在 base_dt（發布時間）附近最接近的整點時刻。

    報告以排定時段（每 3 或 6 小時）標示，發布時間略早或略晚於時段；故取與 indate
    最近的該小時整點。`24時` 視為當日終點＝隔日 00:00（與 `00時` 同為午夜整點）。
    例：indate 10-02 12:38、標題 15時 → 10-02 15:00；indate 09-30 21:50、標題 24時 → 10-01 00:00。
    """
    h = 0 if hour >= 24 else hour
    base_day = base_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    candidates = [base_day + timedelta(days=d, hours=h) for d in (-1, 0, 1)]
    return min(candidates, key=lambda c: abs(c - base_dt))


def report_cutoffs(tables: dict, header_id: int) -> list[tuple]:
    """該事件所有 statusheader 依 indate 排序 → [(seq, statusheader_id, cutoff_iso), …]。

    報次號與統計截止時間「直接取自標題」（第N報-HH時），而非 indate：
      - **seq**：解析標題「第N報」中文/阿拉伯數字（鏡像官方報次，自我校正不靠序位推算）；
        標題無報次（如「結報」「測試」）時延續前一報序號 +1。
      - **cutoff_iso**：解析標題「-HH時」排定時段，套 indate 日期取最近整點（見 `_official_slot`）；
        標題無時段時退回 indate 時刻（保留舊行為，供合成測試/早期事件）。
      - **去重**：相鄰且同一報次標籤、發布間隔 < `_DEDUP_GAP_SEC` 秒者（承辦重複送單）跳過，
        避免報次號偏移（實測山陀兒第十五報/第二十三報各重複一筆，相差約 5 秒）。
    """
    rows = [r for r in tables["statusheader"] if str(r.get("eventheader_id")) == str(header_id)]
    rows.sort(key=lambda r: (r.get("indate") or "9999"))
    out: list[tuple] = []
    prev_key = None
    prev_dt: Optional[datetime] = None
    fallback_seq = 0
    for r in rows:
        title = (r.get("title") or "").strip()
        seq_m = _RE_SEQ.search(title)
        hour_m = _RE_HOUR.search(title)
        seq = _cn_to_int(seq_m.group(1)) if seq_m else None
        hour = int(hour_m.group(1)) if hour_m else None
        indate_dt = _parse_dt(r.get("indate"))

        # 去重：同一報次標籤且發布間隔極短（承辦重複送單）→ 跳過，不污染報次序。
        key = (seq, hour) if seq is not None else title
        if (prev_key is not None and key == prev_key and indate_dt is not None
                and prev_dt is not None
                and abs((indate_dt - prev_dt).total_seconds()) < _DEDUP_GAP_SEC):
            continue
        prev_key, prev_dt = key, indate_dt

        if seq is None:
            seq = fallback_seq + 1
        fallback_seq = seq

        if hour is not None and indate_dt is not None:
            cutoff_iso = _official_slot(indate_dt, hour).isoformat() + "+08:00"
        else:
            cutoff_iso = _to_iso(r.get("indate") or "")
        out.append((seq, int(r["id"]), cutoff_iso))
    return out


# ── content 清理 ────────────────────────────────────────────────

def clean_content(text: Optional[str]) -> str:
    """看板 content → 純文字：<br>→換行、移除其餘 HTML 標籤、壓多餘空白。"""
    if not text:
        return ""
    s = _HTML_BR.sub("\n", text)
    s = _HTML_TAG.sub("", s)
    s = s.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    lines = [ln.strip() for ln in s.split("\n")]
    return "\n".join(ln for ln in lines if ln).strip()


# ── 天氣解析 ────────────────────────────────────────────────────

def _wind_content(row: dict) -> Optional[dict]:
    """wind 列 → composer wind content（蒲福級→代表 m/s）。無平均/陣風皆缺則回 None。

    area 多為鄉鎮名（如「成功鎮」），偶含測站（如「成功鎮(膽曼)」）；不硬拆，原樣當地區名
    （composer 以 township+station_name 組標籤，station_name 留空即顯示原始 area）。
    """
    level_text = row.get("level") or ""
    content: dict = {"township": (row.get("area") or "").strip(), "station_name": ""}
    am = _WIND_AVG.search(level_text)
    gm = _WIND_GUST.search(level_text)
    if am:
        content["wind_speed"] = _LEVEL_MS.get(min(12, int(am.group(1))))
    if gm:
        content["gust_speed"] = _LEVEL_MS.get(min(12, int(gm.group(1))))
    if "wind_speed" not in content and "gust_speed" not in content:
        return None
    return content


def _rain_content(row: dict) -> Optional[dict]:
    """rain 列 → composer rainfall content。

    DB 已提供分級文字（level）與雨量數值（quantity）。composer 以雨量數值自行分級，
    故把 quantity 放入 rainfall_24hr（顯示真實 DB 數值）。⚠ composer 重算的分級可能與
    看板手填 level 略有差異（看板 level 為承辦人判定）；驗證階段以 DB 數值為準。
    area 原樣當地區名（不硬拆測站，避免「站名(鄉鎮)」與「鄉鎮(站名)」混排造成疊字）。
    """
    qty = row.get("quantity")
    if qty is None or qty == "":
        return None
    try:
        amount = float(qty)
    except (ValueError, TypeError):
        return None
    return {"township": (row.get("area") or "").strip(), "station_name": "",
            "rainfall_24hr": amount}


def _latest_weather_sids(tables: dict, header_id: int, cutoff_cmp: str) -> tuple:
    """該事件中，截止時間前最新一筆「有 wind 的 statusheader」與「有 rain 的」。

    看板每次輸入各開一個 statusheader（風速一個、雨量一個），單一 statusheader 不一定同時
    有風與雨。故天氣比照災情採 as-of-cutoff：分別 carry-forward 最新風、最新雨快照，
    確保每報都有完整風雨（回傳 (wind_sid, rain_sid)，可能為 None）。
    """
    wsid_set = {str(r.get("statusheader_id")) for r in tables["wind"]}
    rsid_set = {str(r.get("statusheader_id")) for r in tables["rain"]}
    status = sorted(
        ((r.get("indate") or "", str(r["id"]))
         for r in tables["statusheader"]
         if str(r.get("eventheader_id")) == str(header_id)
         and (r.get("indate") or "") <= cutoff_cmp),
        key=lambda x: x[0],
    )
    wind_sid = next((sid for _, sid in reversed(status) if sid in wsid_set), None)
    rain_sid = next((sid for _, sid in reversed(status) if sid in rsid_set), None)
    return wind_sid, rain_sid


# ── 出動救災（rescue）解析 ──────────────────────────────────────

_HAIXUN_P = re.compile(r"海巡[（(]\s*(\d+)\s*[)）]\s*人")
_HAIXUN_C = re.compile(r"海巡[（(]\s*(\d+)\s*[)）]\s*車")


def _to_int(v) -> int:
    """看板數值欄 → int；空/NULL/非數字回 0（composer 合計需可加總）。"""
    try:
        return int(float(v))
    except (ValueError, TypeError):
        return 0


def _rescue_content(row: dict) -> dict:
    """rescue 列 → composer equipment_dispatch 列（逐鄉鎮出動人車）。

    欄位對應 _RESCUE_UNITS=[消防,義消,民間,警察,義警,民防,國軍,海巡]：
      fire1=消防 fire2=義消 rescue=民間 police1=警察 police2=義警 folk=民防 army=國軍。
    海巡在 DB 存於 other 自由文字（如「海巡(21)人、海巡(10)車」）→ 正則解析數字。
    """
    other = row.get("other") or ""
    hp = _HAIXUN_P.search(other)
    hc = _HAIXUN_C.search(other)
    return {
        "鄉鎮市": (row.get("country") or "").strip(),
        "受困人數": _to_int(row.get("trap")),
        "搶救人數": _to_int(row.get("victims")),
        "送水次": _to_int(row.get("water")),
        "消防人": _to_int(row.get("fire1_p")), "消防車": _to_int(row.get("fire1_c")),
        "義消人": _to_int(row.get("fire2_p")), "義消車": _to_int(row.get("fire2_c")),
        "民間人": _to_int(row.get("rescue_p")), "民間車": _to_int(row.get("rescue_c")),
        "警察人": _to_int(row.get("police1_p")), "警察車": _to_int(row.get("police1_c")),
        "義警人": _to_int(row.get("police2_p")), "義警車": _to_int(row.get("police2_c")),
        "民防人": _to_int(row.get("folk_p")), "民防車": _to_int(row.get("folk_c")),
        "國軍人": _to_int(row.get("army_p")), "國軍車": _to_int(row.get("army_c")),
        "海巡人": _to_int(hp.group(1)) if hp else 0,
        "海巡車": _to_int(hc.group(1)) if hc else 0,
    }


def build_equipment_dispatch(tables: dict, header_id: int, cutoff_cmp: str) -> list[dict]:
    """組某截止時間的「柒、出動救災」逐鄉鎮列。

    ⚠ 各鄉鎮的出動更新各自開不同 statusheader（同天氣），故不能取單一快照——須
    **逐鄉鎮 carry-forward**：每個 country 取 indate ≤ cutoff 的最新一筆 rescue 列，
    否則合計只會反映最後更新的那個鄉鎮。
    """
    indate_by_sid = {
        str(r["id"]): (r.get("indate") or "")
        for r in tables["statusheader"]
        if str(r.get("eventheader_id")) == str(header_id)
        and (r.get("indate") or "") <= cutoff_cmp
    }
    latest: dict[str, tuple] = {}  # country -> (indate, row)
    for r in tables.get("rescue", []):
        sid = str(r.get("statusheader_id"))
        if sid not in indate_by_sid:
            continue
        country = (r.get("country") or "").strip()
        if not country:
            continue
        ind = indate_by_sid[sid]
        if country not in latest or ind >= latest[country][0]:
            latest[country] = (ind, r)
    return [_rescue_content(r) for _, r in sorted(latest.values(), key=lambda x: x[0])]


# ── 河川水位（river）／土石流警戒（stoneyellow＋stonered）────────────
#
# 設計與 rescue 不同：river/stone 採 **最新整批快照**（非逐 row carry-forward）。
# 看板每次輸入河川／土石流時，承辦會在同一個 statusheader 內**重述當下完整警戒清單**
# （例：stoneyellow sid31 與 sid32 內容完全相同＝整批重述；river sid33 列卑南溪+鹿野溪、
# 較晚的 sid36 只列卑南溪＝鹿野溪已退出警戒）。若逐 row carry-forward 會把已退出警戒
# 的河川／村里殘留成 stale 資料，故只取「≤cutoff 最新一筆有資料的 statusheader」整批渲染，
# 與天氣 rain/wind 的 snapshot 模型一致。未發布時 DB 以狀態文字佔位
# （name「水位未達警戒」/ country「未發布土石流○色警戒」、其餘欄空）→ 過濾掉 → 空清單 →
# composer 自動退回「無/未達警戒」骨架。


def _latest_snapshot_sid(tables: dict, header_id: int, cutoff_cmp: str, child: str):
    """該事件中，截止時間前最新一筆「有 child 表列的 statusheader」id（無則 None）。"""
    sid_set = {str(r.get("statusheader_id")) for r in tables.get(child, [])}
    status = sorted(
        ((r.get("indate") or "", str(r["id"]))
         for r in tables["statusheader"]
         if str(r.get("eventheader_id")) == str(header_id)
         and (r.get("indate") or "") <= cutoff_cmp),
        key=lambda x: x[0],
    )
    return next((sid for _, sid in reversed(status) if sid in sid_set), None)


def build_river_levels(tables: dict, header_id: int, cutoff_cmp: str) -> list[dict]:
    """組「參、三 河川水位」逐站列（composer river_levels）。

    取 ≤cutoff 最新一筆含 river 列的 statusheader，整批渲染其有效列。
    name=河川名稱、station=水位站名稱、low=警戒值、height=最高水位。
    未達警戒佔位列（name 含「未達警戒」或無站名）過濾掉 → 空清單。
    """
    sid = _latest_snapshot_sid(tables, header_id, cutoff_cmp, "river")
    if sid is None:
        return []
    out: list[dict] = []
    for r in tables.get("river", []):
        if str(r.get("statusheader_id")) != sid:
            continue
        name = (r.get("name") or "").strip()
        station = (r.get("station") or "").strip()
        if "未達警戒" in name or "未發布" in name or station in ("", "0"):
            continue  # 未發布警戒佔位列
        out.append({
            "河川名稱": name,
            "水位站名稱": station,
            "警戒值": (r.get("low") or "").strip(),
            "最高水位": (r.get("height") or "").strip(),
        })
    return out


def build_debris_flow(tables: dict, header_id: int, cutoff_cmp: str) -> list[dict]:
    """組「肆、三 土石流警戒區發佈情形」逐鄉鎮列（composer debris_flow）。

    黃／紅警戒分存兩表，各取自己 ≤cutoff 最新一筆 statusheader（鏡像天氣風/雨各自
    carry-forward 最新快照）；合併為單一清單，警戒色標 黃色/紅色。
    未發布佔位列（country 含「未發布」或無 village）過濾掉。
    """
    out: list[dict] = []
    for child, color in (("stoneyellow", "黃色"), ("stonered", "紅色")):
        sid = _latest_snapshot_sid(tables, header_id, cutoff_cmp, child)
        if sid is None:
            continue
        for r in tables.get(child, []):
            if str(r.get("statusheader_id")) != sid:
                continue
            country = (r.get("country") or "").strip()
            village = (r.get("village") or "").strip()
            if "未發布" in country or "未達" in country or not village:
                continue  # 未發布警戒佔位列
            out.append({
                "警戒色": color,
                "鄉鎮市": country,
                "村里": village,
                "數量": (r.get("number") or "").strip(),
            })
    return out


# ── 各鄉鎮市災害應變中心開設層級（citycenter）────────────────────
#
# citycenter 為整批快照表（沿用 _latest_snapshot_sid，與 river/stone 同模型）：每個
# statusheader 內承辦於 level1/2/3 三欄各重述「該層級開設的鄉鎮市清單」（頓號分隔），
# level*_num 為數量（偶見全形數字，故 成立數 改以解析後清單長度為準）。
# 映射 level1→一級開設、level2→二級開設、level3→三級常設；「未開設」DB 無對應欄，
# 以臺東縣 16 鄉鎮市扣除已開設者推得（補齊人工版固定四列格式）。同 sid 偶有多筆
# （不同回報單位）→ 取「已開設鄉鎮最多」一筆，避免殘留空列洗掉全貌。

# 臺東縣 16 鄉鎮市（與 report_composer.TAITUNG_TOWNSHIPS 同；本檔不 import composer 保持解耦）
_TAITUNG_TOWNSHIPS = (
    "臺東市", "成功鎮", "關山鎮", "卑南鄉", "大武鄉", "太麻里鄉", "東河鄉",
    "長濱鄉", "鹿野鄉", "池上鄉", "綠島鄉", "延平鄉", "海端鄉", "達仁鄉",
    "金峰鄉", "蘭嶼鄉",
)


def _split_townships(text) -> list[str]:
    """頓號分隔的鄉鎮市字串 → 清單（去空白/空項/重複，保序；含承辦殘留的尾端頓號）。"""
    out: list[str] = []
    for part in (text or "").split("、"):
        name = part.strip()
        if name and name not in out:
            out.append(name)
    return out


def build_emergency_setup(tables: dict, header_id: int, cutoff_cmp: str) -> list[dict]:
    """組「肆、一 各鄉鎮市成立災害應變中心情形」逐層級列（composer emergency_setup）。

    citycenter 整批快照：level1/2/3 → 一級開設/二級開設/三級常設；「未開設」以臺東縣
    16 鄉鎮市扣除已開設推得。成立數取解析後清單長度（避全形 num 欄）。
    無 citycenter 快照 → 回 []（composer 退回 0 骨架）。
    """
    _require_columns(tables.get("citycenter", []), "citycenter",
                     ("level1_city", "level2_city", "level3_city"))
    sid = _latest_snapshot_sid(tables, header_id, cutoff_cmp, "citycenter")
    if sid is None:
        return []
    rows = [r for r in tables.get("citycenter", []) if str(r.get("statusheader_id")) == sid]
    if not rows:
        return []
    levels = ("level1_city", "level2_city", "level3_city")
    best = max(rows, key=lambda r: sum(len(_split_townships(r.get(c))) for c in levels))
    l1, l2, l3 = (_split_townships(best.get(c)) for c in levels)
    opened = set(l1) | set(l2) | set(l3)
    un = [c for c in _TAITUNG_TOWNSHIPS if c not in opened]
    return [
        {"類別": "一級開設", "成立數": str(len(l1)), "鄉鎮市名稱": "、".join(l1)},
        {"類別": "二級開設", "成立數": str(len(l2)), "鄉鎮市名稱": "、".join(l2)},
        {"類別": "三級常設", "成立數": str(len(l3)), "鄉鎮市名稱": "、".join(l3)},
        {"類別": "未開設", "成立數": str(len(un)), "鄉鎮市名稱": "、".join(un)},
    ]


# ── 撤離（evacuation）／收容（shelter）─────────────────────────────
#
# 設計與 river/stone 不同：撤離/收容採 **逐實體 carry-forward**（比 rescue 更細一層）。
# 實測山陀兒：statusheader 為**混合型**——有的整批重述全縣鄉鎮（sid108=11鄉鎮），
# 有的只更新少數（sid111=2鄉鎮）。若取最新整批快照，部分更新的 sid 會洗掉全貌；
# 故每個實體（撤離=鄉鎮+村里、收容=鄉鎮+收容場所）各取 ≤cutoff 最新一筆（不加總，
# 取代式更新），與 rescue 逐鄉鎮 carry-forward 同理。未發布以狀態文字佔位
# （remark/house「目前無疏散撤離情形」「目前尚未開設收容處所」、country 空）→ 過濾。


def _require_columns(rows: list[dict], table: str, expected: tuple) -> None:
    """schema 護欄：表非空但缺預期欄位 → raise，避免看板改 schema 後無聲產空報告。"""
    if not rows:
        return
    missing = [c for c in expected if c not in rows[0]]
    if missing:
        raise KeyError(f"board_export：表「{table}」缺欄位 {missing}（看板 schema 可能已變更）")


def _carry_forward_rows(
    tables: dict, header_id: int, cutoff_cmp: str, child: str, key_fields: tuple,
) -> list[dict]:
    """逐實體 carry-forward：每個 key_fields 組合取 indate ≤ cutoff 的最新一筆原始列。

    回傳依 indate 排序的原始 DB 列（呼叫端再映射成 composer 欄位）。
    key 任一欄為空的列視為佔位/無效 → 跳過。
    """
    indate_by_sid = {
        str(r["id"]): (r.get("indate") or "")
        for r in tables["statusheader"]
        if str(r.get("eventheader_id")) == str(header_id)
        and (r.get("indate") or "") <= cutoff_cmp
    }
    latest: dict[tuple, tuple] = {}  # key -> (indate, row)
    for r in tables.get(child, []):
        sid = str(r.get("statusheader_id"))
        if sid not in indate_by_sid:
            continue
        key = tuple((r.get(f) or "").strip() for f in key_fields)
        if not all(key):
            continue  # 佔位/未發布列（如 country 空）
        ind = indate_by_sid[sid]
        if key not in latest or ind >= latest[key][0]:
            latest[key] = (ind, r)
    return [r for _, r in sorted(latest.values(), key=lambda x: x[0])]


def build_evacuation_rows(tables: dict, header_id: int, cutoff_cmp: str) -> list[dict]:
    """組「伍、一 撤離人數」逐村里列（composer evacuation_rows）。逐(鄉鎮,村里) carry-forward。"""
    _require_columns(tables.get("evacuation", []), "evacuation",
                     ("country", "village", "predict", "real", "total"))
    rows = _carry_forward_rows(tables, header_id, cutoff_cmp, "evacuation",
                               ("country", "village"))
    return [{
        "鄉鎮市": (r.get("country") or "").strip(),
        "村里": (r.get("village") or "").strip(),
        "地點": (r.get("point") or "").strip(),
        "預計撤離": (r.get("predict") or "").strip(),
        "實際撤離": (r.get("real") or "").strip(),
        "累計撤離": (r.get("total") or "").strip(),
        "撤離時間": (r.get("dotime") or "").strip(),
        "收容處所": (r.get("house") or "").strip(),
        "備註": (r.get("remark") or "").strip(),
    } for r in rows]


def build_shelter_rows(tables: dict, header_id: int, cutoff_cmp: str) -> list[dict]:
    """組「伍、二 收容情形」逐收容處所列（composer shelter_rows）。逐(鄉鎮,收容場所) carry-forward。"""
    _require_columns(tables.get("shelter", []), "shelter",
                     ("country", "house", "accept_total", "accept_m", "accept_w"))
    rows = _carry_forward_rows(tables, header_id, cutoff_cmp, "shelter",
                               ("country", "house"))
    return [{
        "鄉鎮市": (r.get("country") or "").strip(),
        "收容場所": (r.get("house") or "").strip(),
        "收容男": (r.get("accept_m") or "").strip(),
        "收容女": (r.get("accept_w") or "").strip(),
        "收容合計": (r.get("accept_total") or "").strip(),
        "聯絡人": (r.get("contact") or "").strip(),
        "聯絡電話": (r.get("phone") or "").strip(),
    } for r in rows]


# ── 人命傷亡（casualties）／登山聯繫（mountcontact）／漁工安置（fisherman）──
#
# 三表均為 **整批快照**（沿用 _latest_snapshot_sid，非逐實體 carry-forward）：
# 每個 statusheader 內承辦重述當下完整狀態——casualties 列出當下所有有傷亡的鄉鎮、
# mountcontact/fisherman 為單列彙總統計。實測山陀兒 seq21(sid122)：casualties 三鄉鎮
# 同列於 sid122；mountcontact 同 sid 偶有多筆重複列（承辦補登殘留）→ 取最完整一筆；
# fisherman 單列、people/total 為「N船M人」自由文字。故只取「≤cutoff 最新一筆有資料的
# statusheader」整批渲染，與 river/stone snapshot 模型一致。


def build_casualty_rows(tables: dict, header_id: int, cutoff_cmp: str) -> list[dict]:
    """組「陸、一 人命傷亡」逐鄉鎮列（composer casualty_rows）。整批快照。

    death/missing 多為空字串（看板僅在有數字時填，多數鄉鎮只記受傷）→ 映射為 0。
    country 空的佔位列過濾。
    """
    _require_columns(tables.get("casualties", []), "casualties",
                     ("country", "death", "missing", "injured", "remark"))
    sid = _latest_snapshot_sid(tables, header_id, cutoff_cmp, "casualties")
    if sid is None:
        return []
    out: list[dict] = []
    for r in tables.get("casualties", []):
        if str(r.get("statusheader_id")) != sid:
            continue
        country = (r.get("country") or "").strip()
        if not country:
            continue  # 佔位/無效列
        out.append({
            "鄉鎮市別": country,
            "死亡": _to_int(r.get("death")),
            "失蹤": _to_int(r.get("missing")),
            "受傷": _to_int(r.get("injured")),
            "備註": (r.get("remark") or "").strip(),
        })
    return out


# 登山聯繫：composer 列名（件次/人數）→ mountcontact DB 欄。鍵須對齊 report_composer._CLIMBING_PAIRS。
_MOUNTCONTACT_MAP = {
    "未上山件次": "adviseout_t", "未上山人數": "adviseout_p",
    "已入山件次": "advisein_t", "已入山人數": "advisein_p",
    "已下山件次": "contactouted_t", "已下山人數": "contactouted_p",
    "正下山件次": "contactouting_t", "正下山人數": "contactouting_p",
    "就地避難件次": "contactlocal_t", "就地避難人數": "contactlocal_p",
    "尚未聯繫件次": "contactno_t", "尚未聯繫人數": "contactno_p",
}


def build_climbing_liaison(tables: dict, header_id: int, cutoff_cmp: str) -> dict:
    """組「肆、四 登山聯繫」彙總 dict（composer climbing_liaison）。整批快照·單列。

    同 statusheader 偶有多筆重複列（部分欄位空）→ 取「非空欄位最多」一筆，避開殘留空列。
    回傳 dict（鍵見 _MOUNTCONTACT_MAP），值為 int；無資料回 {}（composer 退回全 0 骨架）。
    """
    _require_columns(tables.get("mountcontact", []), "mountcontact",
                     tuple(_MOUNTCONTACT_MAP.values()))
    sid = _latest_snapshot_sid(tables, header_id, cutoff_cmp, "mountcontact")
    if sid is None:
        return {}
    rows = [r for r in tables.get("mountcontact", []) if str(r.get("statusheader_id")) == sid]
    if not rows:
        return {}
    best = max(rows, key=lambda r: sum(1 for v in r.values() if (v or "").strip()))
    return {label: _to_int(best.get(col)) for label, col in _MOUNTCONTACT_MAP.items()}


def build_fisher_relocation(tables: dict, header_id: int, cutoff_cmp: str) -> str:
    """組「肆、五 漁工安置」彙總字串（composer fisher_relocation）。整批快照·單列。

    people/total 為「N船M人」自由文字；全零→回 ''（composer 顯示「無」），
    非零→回敘述字串（採累計欄 total，附統計時間）。
    """
    _require_columns(tables.get("fisherman", []), "fisherman",
                     ("dotime", "people", "total"))
    sid = _latest_snapshot_sid(tables, header_id, cutoff_cmp, "fisherman")
    if sid is None:
        return ""
    rows = [r for r in tables.get("fisherman", []) if str(r.get("statusheader_id")) == sid]
    if not rows:
        return ""
    r = rows[-1]
    total = (r.get("total") or "").strip()
    dotime = (r.get("dotime") or "").strip()
    nums = re.findall(r"\d+", total)
    if not nums or all(n == "0" for n in nums):
        return ""  # 全零 → composer 顯示「無」
    return f"累計安置漁工 {total}" + (f"（統計時間：{dotime}）" if dotime else "")


# ── 地區淹水（floodview）／水利設施供水（water）────────────────────
#
# 兩表均為 **整批快照**（沿用 _latest_snapshot_sid，與 casualties/river 同模型）：每個
# statusheader 內承辦重述當下完整狀態。注意這兩張是「概況／戶數」而非人工版的「逐點明細」
# （逐點淹水屬 flooddetail，全事件僅佔位列；逐設施損害看板未建表）→ 故採 DB 原生欄位：
#   - floodview：area 區域、over 淹水（處數）、recovered 已退、recovering 退水中、remark 說明。
#     未淹水時承辦以整列留白＋remark「無淹水災情」佔位 → 過濾 → 空清單 → composer 退「無」。
#   - water：affect 影響戶數、repaired 已修復、forrepaire 待修復、remark 說明。
#     未停水時以 affect/repaired/forrepaire 全 0 ＋ remark「供水正常」佔位 → 過濾。
# composer 以欄位鍵（「區域」／「影響戶數」）辨識 DB 原生格式並渲染對應表頭。


def build_floodview_rows(tables: dict, header_id: int, cutoff_cmp: str) -> list[dict]:
    """組「參、四 地區淹水情形」逐區列（composer flooding，DB 原生概況欄位）。整批快照。

    取 ≤cutoff 最新一筆含 floodview 列的 statusheader，整批渲染其有效列。
    area/over/recovered/recovering 全空之留白列（承辦「無淹水災情」佔位）過濾掉 → 空清單。
    """
    _require_columns(tables.get("floodview", []), "floodview",
                     ("area", "over", "recovered", "recovering", "remark"))
    sid = _latest_snapshot_sid(tables, header_id, cutoff_cmp, "floodview")
    if sid is None:
        return []
    out: list[dict] = []
    for r in tables.get("floodview", []):
        if str(r.get("statusheader_id")) != sid:
            continue
        area = (r.get("area") or "").strip()
        over = (r.get("over") or "").strip()
        recovered = (r.get("recovered") or "").strip()
        recovering = (r.get("recovering") or "").strip()
        if not (area or over or recovered or recovering):
            continue  # 整列留白佔位（remark「無淹水災情」）
        out.append({
            "區域": area,
            "淹水": over,
            "已退": recovered,
            "退水中": recovering,
            "備註": (r.get("remark") or "").strip(),
        })
    return out


def build_water_rows(tables: dict, header_id: int, cutoff_cmp: str) -> list[dict]:
    """組「參、五 水利設施／供水」逐單位列（composer water_facility，DB 原生戶數欄位）。整批快照。

    取 ≤cutoff 最新一筆含 water 列的 statusheader，整批渲染其有效列。
    affect/repaired/forrepaire 全 0 之列（承辦「供水正常」佔位）過濾掉 → 空清單。
    單位別由 unit 表解析（water.unit_id；多為自來水第十區管理處）。
    """
    _require_columns(tables.get("water", []), "water",
                     ("affect", "repaired", "forrepaire", "remark"))
    sid = _latest_snapshot_sid(tables, header_id, cutoff_cmp, "water")
    if sid is None:
        return []
    unit_by_id = {str(u["id"]): (u.get("unit") or "") for u in tables.get("unit", [])}
    out: list[dict] = []
    for r in tables.get("water", []):
        if str(r.get("statusheader_id")) != sid:
            continue
        affect = (r.get("affect") or "").strip()
        repaired = (r.get("repaired") or "").strip()
        forrepaire = (r.get("forrepaire") or "").strip()
        if _to_int(affect) == 0 and _to_int(repaired) == 0 and _to_int(forrepaire) == 0:
            continue  # 全 0 佔位（remark「供水正常」）
        out.append({
            "單位別": unit_by_id.get(str(r.get("unit_id")), "").strip(),
            "影響戶數": affect,
            "已修復": repaired,
            "待修復": forrepaire,
            "說明": (r.get("remark") or "").strip(),
        })
    return out


# ── 維生管線·電力（electricity）─────────────────────────────────
#
# electricity 為全縣停電「累計彙總單列」（affect 曾停電戶數、repaired 修復、forrepaire 搶修中、
# remark 說明），每個 statusheader 重述當下累計狀態 → **整批快照·carry-forward 最新一筆**
# （沿用 _latest_snapshot_sid，同 fisherman 單列）。與 floodview/water 不同：電力是 composer
# 維生管線「恆存的固定列」，0 戶/供電正常也要顯示（顯示累計狀態，不過濾佔位）。
# ⚠ 承辦偶未把最新自由文字（eventdetail 維生管線(電力)）同步回此結構表 → 結構表可能落後於
# 自由文字；本流程「每報以結構表為準」（使用者拍板：正式運行統一接 DB 結構表，承辦補登缺口
# 由上游提醒）。無任何 electricity 快照 → 回 {}（composer 退回 routed 自由文字／官話）。


def build_electricity(tables: dict, header_id: int, cutoff_cmp: str) -> dict:
    """組「陸、二 維生管線（電力）」結構列（composer electricity）。整批快照·單列 carry-forward。

    取 ≤cutoff 最新一筆含 electricity 列的 statusheader；同 sid 偶有多筆 → 取曾停電戶數最大
    （最完整累計）一筆。回傳 dict（影響數目／搶修完成／尚待修復／備註／單位別），無快照回 {}。
    """
    _require_columns(tables.get("electricity", []), "electricity",
                     ("affect", "repaired", "forrepaire", "remark"))
    sid = _latest_snapshot_sid(tables, header_id, cutoff_cmp, "electricity")
    if sid is None:
        return {}
    rows = [r for r in tables.get("electricity", []) if str(r.get("statusheader_id")) == sid]
    if not rows:
        return {}
    r = max(rows, key=lambda x: _to_int(x.get("affect")))
    unit_by_id = {str(u["id"]): (u.get("unit") or "") for u in tables.get("unit", [])}
    return {
        "單位別": unit_by_id.get(str(r.get("unit_id")), "").strip(),
        "影響數目": (r.get("affect") or "").strip(),
        "搶修完成": (r.get("repaired") or "").strip(),
        "尚待修復": (r.get("forrepaire") or "").strip(),
        "備註": (r.get("remark") or "").strip(),
    }


# ── 交通災情（陸.三）＋壹章一行式摘要 ──────────────────────────────
#
# 「壹、災情簡要」DB 無專屬欄位（statusheader 僅 title/indate）；人工版壹的一行摘要是承辦
# 手寫彙整。故各子項摘要由本層**從已接的結構表規則化算出**（不交 LLM；政府報告不得由 AI
# 編造停電戶數/傷亡數）——數字 100% 來自 DB，可重現、可 pytest。完整明細仍留在參/肆/伍/陸/柒。
# 交通另分兩處：陸.三＝道路明細逐單位（traffic_incidents）；壹.七＝道路處數＋大眾運輸分項摘要。

_ROAD_CAT = "交通運輸(道路)"
_TRANSIT_CAT = "交通運輸(鐵路、公車、船班、航空)"
_TRANSIT_MODES = ("鐵路", "船舶", "航空", "客運")
# 列首流水號（1. / 1、/ (一) / （1）/ 一、）→ 去除，讓摘要乾淨。
_LIST_PREFIX = re.compile(
    r"^(?:(?:[0-9]+|[一二三四五六七八九十]+)(?:[.](?!\d)|[、:：)])|[（(][^）)]{1,4}[）)][.、:：)]?)\s*")


def _eventdetail_asof(tables: dict, header_id: int, cutoff_cmp: str, type_names: set) -> list[dict]:
    """該事件、addtime ≤ cutoff、eventtype 名稱在 type_names 內的 eventdetail（依 addtime 升冪）。"""
    type_ids = {str(r["id"]) for r in tables["eventtype"] if (r.get("type") or "") in type_names}
    rows = [
        r for r in tables["eventdetail"]
        if str(r.get("header_id")) == str(header_id)
        and str(r.get("type_id")) in type_ids
        and (r.get("addtime") or "") <= cutoff_cmp
    ]
    rows.sort(key=lambda r: r.get("addtime") or "")
    return rows


def build_water_facility_notices(
    tables: dict, header_id: int, cutoff_iso: str, *,
    source_system: str, source_mode: str, source_locator: str,
    workflow_run_id: str = "",
) -> list[dict]:
    """Retain complete board notices when facility details are unavailable.

    The building-damage category also contains drainage works. Select the latest
    notice per category/unit before matching, so cleared/replaced text cannot
    resurrect an older notice. Do not infer facility counts or repair completion.
    """
    categories = {"建築物毀損件數及情形", "水利設施損害搶修情形"}
    cutoff_cmp = cutoff_iso[:19].replace("T", " ")
    rows = _eventdetail_asof(tables, header_id, cutoff_cmp, categories)
    types = {str(row['id']): row.get('type') or '' for row in tables.get('eventtype', [])}
    units = {str(row['id']): row.get('unit') or '' for row in tables.get('unit', [])}
    latest = {}
    for raw in sorted(rows, key=lambda row: (row.get('addtime') or '',
                                             str(row.get('id') or '').zfill(20))):
        try:
            datetime.strptime(str(raw.get('addtime') or ''), '%Y-%m-%d %H:%M:%S')
        except ValueError:
            continue
        latest[(str(raw.get('type_id')), str(raw.get('unit_id')))] = raw
    notices = []
    for raw in latest.values():
        content = clean_content(raw.get('content'))
        category = types.get(str(raw.get('type_id')), '')
        if not content:
            continue
        if category != "水利設施損害搶修情形" and not re.search(
            r"區域排水|區排|排水(?:口|渠道)|堤防|護岸|抽水站|水閘門|水門|水利設施", content
        ):
            continue
        source = _source_descriptor(
            'eventdetail', raw, 'content', cutoff_iso=cutoff_iso,
            source_system=source_system, source_mode=source_mode,
            source_locator=source_locator, workflow_run_id=workflow_run_id,
        )
        notices.append({
            'content': content, 'category': category,
            'department': units.get(str(raw.get('unit_id')), '').strip(),
            'reported_at': _to_iso(str(raw['addtime'])),
            'source': source,
            'source_record': {key: raw.get(key) for key in
                              ('id', 'header_id', 'type_id', 'unit_id', 'addtime', 'content')},
        })
    return notices


def build_support_notices(
    tables: dict, header_id: int, cutoff_iso: str, *,
    source_system: str, source_mode: str, source_locator: str,
    workflow_run_id: str = "",
) -> list[dict]:
    """Chapter 8: the three requested board category/unit narratives, as of cutoff.

    Select the latest row before inspecting its content. A cleared latest row
    must not revive an older notice. These are original notices, not inferred
    inter-county support or A3a dispatch totals.
    """
    targets = (
        ("兵力支援", "陸軍臺東地區指揮部"),
        ("兵力支援", "臺東縣後備指揮部"),
        ("環境管理", "臺東縣環境保護局"),
    )
    normalize = lambda value: str(value or '').strip().replace('台', '臺')
    types = {str(row['id']): normalize(row.get('type')) for row in tables.get('eventtype', [])}
    units = {str(row['id']): normalize(row.get('unit')) for row in tables.get('unit', [])}
    cutoff_cmp = cutoff_iso[:19].replace('T', ' ')
    latest = {}
    for raw in sorted(tables.get('eventdetail', []), key=lambda row: (
        str(row.get('addtime') or ''), str(row.get('id') or '').zfill(20)
    )):
        key = (types.get(str(raw.get('type_id'))), units.get(str(raw.get('unit_id'))))
        when = str(raw.get('addtime') or '')
        if key not in targets or str(raw.get('header_id')) != str(header_id) or when > cutoff_cmp:
            continue
        try:
            datetime.strptime(when, '%Y-%m-%d %H:%M:%S')
        except ValueError:
            continue
        latest[key] = raw
    notices = []
    for category, department in targets:
        raw = latest.get((category, department))
        notice = {'category': category, 'department': department, 'content': '',
                  'reported_at': None, 'source': {}, 'source_record': None}
        if raw is not None:
            notice.update(
                content=clean_content(raw.get('content')),
                reported_at=_to_iso(str(raw['addtime'])),
                source=_source_descriptor(
                    'eventdetail', raw, 'content', cutoff_iso=cutoff_iso,
                    source_system=source_system, source_mode=source_mode,
                    source_locator=source_locator, workflow_run_id=workflow_run_id,
                ),
                source_record={key: raw.get(key) for key in
                               ('id', 'header_id', 'type_id', 'unit_id', 'addtime', 'content')},
            )
        notices.append(notice)
    return notices


def build_traffic_incidents(tables: dict, header_id: int, cutoff_cmp: str) -> list[dict]:
    """組「陸、三 交通災情狀況」逐單位道路明細（composer traffic_incidents）。

    取 `交通運輸(道路)` eventdetail，依 unit_id dedup 取最新一筆（鏡像看板當下狀態）。
    每筆 → {類別=道路, 內容, 來源單位}；內容空白列過濾。來源單位由 unit 表解析。
    """
    rows = _eventdetail_asof(tables, header_id, cutoff_cmp, {_ROAD_CAT})
    unit_by_id = {str(u["id"]): (u.get("unit") or "") for u in tables.get("unit", [])}
    latest: dict = {}  # unit_id -> row（rows 已升冪 → 後者覆蓋＝最新）
    for r in rows:
        latest[r.get("unit_id")] = r
    out: list[dict] = []
    for r in sorted(latest.values(), key=lambda r: r.get("addtime") or ""):
        content = clean_content(r.get("content"))
        if not content:
            continue  # 承辦留空（多為警察局早期空列）
        out.append({
            "類別": "道路",
            "內容": content,
            "來源單位": unit_by_id.get(str(r.get("unit_id")), "").strip(),
            "_source_record_id": r.get("id"),
        })
    return out


def _extract_transit_segment(text: str, mode: str) -> str:
    """依運輸別分段保留來源敘述；空段待確認，不用關鍵字推斷正常。

    不裁切後段，避免遺漏例外、時間條件與仍待確認的路線。
    """
    m = re.search(rf"[一二三四五六七八九十]、\s*{mode}", text)
    if not m:
        return ""
    start = m.end()
    nxt = re.search(r"[一二三四五六七八九十]、\s*(?:鐵路|船舶|航空|客運|公路)", text[start:])
    body = text[start:start + nxt.start()] if nxt else text[start:]
    keep: list[str] = []
    for ln in body.split("\n"):
        ln = _LIST_PREFIX.sub("", ln.strip(" ：:　")).strip().rstrip("。.．")
        if ln and ln not in keep:
            keep.append(ln)
    return "、".join(keep) if keep else "未提供運行情況，待確認"


def build_traffic_summary(tables: dict, header_id: int, cutoff_cmp: str) -> str:
    """組「壹、六 交通狀況」一行式摘要（道路處數＋大眾運輸分項；composer traffic_summary）。

    道路：traffic_incidents 列數與來源單位（明細在陸.三）。
    大眾運輸：取最新一筆 `交通運輸(鐵路…)` eventdetail，逐運輸別保留通報敘述。
    回傳已縮排（全形空白）多行字串；無任何內容 → 回 ""（composer 退回 routed/「無」）。
    """
    parts: list[str] = []
    incidents = build_traffic_incidents(tables, header_id, cutoff_cmp)
    if incidents:
        from backend.services.report_text_rules import road_summary
        parts.append(road_summary([i['來源單位'] for i in incidents]))
    transit = _eventdetail_asof(tables, header_id, cutoff_cmp, {_TRANSIT_CAT})
    if transit:
        text = clean_content(transit[-1].get("content"))
        for mode in _TRANSIT_MODES:
            seg = _extract_transit_segment(text, mode)
            if seg:
                parts.append(f"{mode}：{seg}。")  # 行尾統一句號（與道路行一致）
    return "\n".join(f"　　{p}" for p in parts) if parts else ""


# ── 壹章一行式摘要（電力/傷亡/河川/疏散收容；規則算，不交 LLM）─────────
#
# 雙軌取數策略（使用者 2026-06-21 拍板）：災情看板同一主題承辦可「結構表 + 自由文字」雙軌輸入，
# 常結構表只填一部分、自由文字寫全縣彙總（已實證撤離 969 vs 2,763、電力 0 vs 320，自由文字較新較全）。
#   - 有自由文字彙總 → 以自由文字為主；無 → 用結構表。
#   - 自由文字與結構表**不一致** → 兩個都印＋標來源＋「（資料來源落差，待人工確認）」，
#     **不替承辦選**、攤開給 A6 人工審核。數字一律規則式抽取（regex），不交 LLM（可重現）。


def _latest_freetext(tables: dict, header_id: int, cutoff_cmp: str, type_name: str) -> tuple:
    """該分類 ≤cutoff 最新一筆 eventdetail 的（清理後內容, 回報單位名）；無則 ("","")。"""
    rows = _eventdetail_asof(tables, header_id, cutoff_cmp, {type_name})
    if not rows:
        return "", ""
    r = rows[-1]
    unit_by_id = {str(u["id"]): (u.get("unit") or "") for u in tables.get("unit", [])}
    return clean_content(r.get("content")), unit_by_id.get(str(r.get("unit_id")), "").strip()


def _ft_sentence(text: str, anchor: str) -> str:
    """回傳 text 中含 anchor 的那一小句（以。\\n；切）；找不到回 anchor 本身。"""
    for seg in re.split(r"[。\n；]", text or ""):
        if anchor and anchor in seg:
            return seg.strip()
    return anchor


# ── 衝突標示旗標（不默默覆蓋，雙值+建議+理由+人工確認留存後台）──
# 高敏感主題（撤離/收容/傷亡/受災戶）衝突時必列人工確認；系統建議依既有拍板逐主題給，
# 不是新規則——只是把「已經在做的取捨」寫成機器可讀欄位。E008 見 anomaly_taxonomy.md。
HIGH_SENSITIVITY_TOPICS = frozenset({
    "evacuation", "shelter", "casualty", "damaged_household", "equipment_dispatch",
})

_CONFLICT_SUGGESTION = {
    # topic → (system_suggestion, reason)
    "power": ("structured",
              "結構表為 carry-forward 累計較完整（2026-06-21 拍板每報以結構表為準）；"
              "自由文字多為承辦未回填的較新註記"),
    "evacuation": ("freetext",
                   "承辦自由文字為最新彙總（優先以承辦輸入文字為基準）；結構表常漏建列"),
    "shelter": ("freetext",
                "承辦自由文字為最新彙總（優先以承辦輸入文字為基準）；結構表常漏建列"),
    "casualty": ("freetext",
                 "承辦自由文字為最新彙總（優先以承辦輸入文字為基準）"),
    "equipment_dispatch": (
        "structured",
        "出動人車以災情看板 rescue 為主；EMIC A3 僅供看板缺漏時的縣級合計補位",
    ),
}


def _make_conflict(topic: str, label: str, structured_value: int,
                   freetext_value: int, unit: str, excerpt: str) -> dict:
    """組一筆結構化衝突旗標（落 run_alarms.detail 與 A6 payload 用）。"""
    suggestion, reason = _CONFLICT_SUGGESTION.get(topic, ("freetext", "承辦自由文字優先"))
    return {
        "topic": topic,
        "label": label,
        "structured_value": structured_value,
        "freetext_value": freetext_value,
        "freetext_unit": unit or "",
        "freetext_excerpt": excerpt,
        "system_suggestion": suggestion,
        "reason": reason,
        "requires_human_review": topic in HIGH_SENSITIVITY_TOPICS,
        "severity": "P2",
    }


def make_source_conflict(
    topic: str,
    label: str,
    primary_value,
    secondary_value,
    *,
    primary_source: dict,
    secondary_source: dict,
) -> dict:
    """沿用 source_conflicts 契約建立跨系統衝突，正文仍保留 primary_value。"""
    suggestion, reason = _CONFLICT_SUGGESTION.get(topic, ("structured", "主要來源優先"))
    return {
        "topic": topic,
        "label": label,
        # 保留舊欄位，既有 run_alarms / A6 消費端不需另造結構。
        "structured_value": primary_value,
        "freetext_value": secondary_value,
        "freetext_unit": "",
        "freetext_excerpt": "",
        # 新欄位把跨系統雙值與來源描述說清楚。
        "primary_value": primary_value,
        "secondary_value": secondary_value,
        "primary_source": primary_source,
        "secondary_source": secondary_source,
        "system_suggestion": suggestion,
        "reason": reason,
        "requires_human_review": topic in HIGH_SENSITIVITY_TOPICS,
        "severity": "P2",
    }


def _dual_source(label: str, unit_word: str, structured_num: int,
                 freetext: str, unit: str, pattern: str, *, topic: str):
    """自由文字抽到彙總數且 ≠ 結構表 → {"text": 兩數並陳字串, "conflict": 結構化旗標}；
    否則 None（用結構表）。text 與舊版字串完全相同（正文零回歸）。"""
    m = re.search(pattern, freetext or "")
    if not m:
        return None
    freetext_num = int(m.group(1).replace(",", ""))
    if freetext_num == structured_num:
        return None  # 一致 → 不必並陳
    seg = _ft_sentence(freetext, m.group(0))
    src = f"自由文字（{unit}）" if unit else "自由文字"
    text = (f"{label}：結構表 {structured_num} {unit_word}；"
            f"{src}{seg}（資料來源落差，待人工確認）")
    return {"text": text,
            "conflict": _make_conflict(topic, label, structured_num, freetext_num, unit, seg)}


def build_summary_power(electricity: dict, water_facility: list,
                        power_freetext: str = "", power_unit: str = "",
                        *, conflicts: list | None = None,
                        telecom_freetext: str = "", telecom_unit: str = "") -> str:
    """壹.二「電力、民生用水、電信災情」一行摘要。數字取自 electricity 結構列／water 表。

    電力雙軌：結構表「仍停電」與台電自由文字「仍停電N戶」不一致 → 兩數並陳（待人工確認），
    並在 conflicts（呼叫端給 list 時）追加一筆結構化旗標。
    """
    a = (electricity.get("影響數目") or "0").strip() or "0"
    r = (electricity.get("搶修完成") or "0").strip() or "0"
    f = (electricity.get("尚待修復") or "0").strip() or "0"
    if water_facility:
        water = "；".join(
            f"{w.get('單位別', '')}影響 {w.get('影響戶數', '')} 戶" for w in water_facility)
    else:
        water = "未提供，待確認"
    m = re.search(r"仍停電\s*([\d,]+)\s*戶", power_freetext or "")
    if not electricity:
        power_line = "(一)電力：未提供，待確認。"
    elif m and int(m.group(1).replace(",", "")) != _to_int(f):
        seg = _ft_sentence(power_freetext, m.group(0))
        src = f"自由文字（{power_unit}）" if power_unit else "自由文字"
        power_line = (f"(一)電力（資料來源落差，待人工確認）：結構表 曾停電 {a} 戶、仍停電 {f} 戶；"
                      f"{src}{seg}。")
        if conflicts is not None:
            conflicts.append(_make_conflict(
                "power", "電力仍停電", _to_int(f),
                int(m.group(1).replace(",", "")), power_unit, seg))
    else:
        power_line = f"(一)電力：曾停電 {a} 戶、修復 {r} 戶、仍停電 {f} 戶。"
    telecom = "未提供，待確認"
    if telecom_freetext.strip():
        # 保留通報原文，不把缺資料或故障通報改寫成「正常」。
        telecom = f"{telecom_unit}：" if telecom_unit else ""
        telecom += " ".join(telecom_freetext.split())
    return f"{power_line}(二)民生用水：{water}。(三)電信：{telecom}"


def build_summary_casualty(casualty_rows: list, casualty_freetext: str = "",
                           *, casualty_unit: str = "",
                           conflicts: list | None = None) -> str:
    """壹.三「人命傷亡情形」一行摘要。Σ死亡/失蹤/受傷；全 0 → ""（印「無」）。

    傷亡雙軌：結構表 Σ受傷 與自由文字「受傷N人」不一致 → 兩數並陳（待人工確認），
    並在 conflicts（呼叫端給 list 時）追加一筆結構化旗標（高敏感，必人工確認）。
    """
    if not casualty_rows:
        return ""
    d = sum(_to_int(r.get("死亡")) for r in casualty_rows)
    m = sum(_to_int(r.get("失蹤")) for r in casualty_rows)
    i = sum(_to_int(r.get("受傷")) for r in casualty_rows)
    ftm = re.search(r"受傷\s*([\d,]+)\s*人", casualty_freetext or "")
    if ftm and int(ftm.group(1).replace(",", "")) != i:
        seg = _ft_sentence(casualty_freetext, ftm.group(0))
        if conflicts is not None:
            conflicts.append(_make_conflict(
                "casualty", "受傷", i,
                int(ftm.group(1).replace(",", "")), casualty_unit, seg))
        return f"傷亡：結構表 受傷 {i} 人；自由文字{seg}（資料來源落差，待人工確認）"
    parts = []
    if d:
        parts.append(f"死亡 {d} 人")
    if m:
        parts.append(f"失蹤 {m} 人")
    if i:
        parts.append(f"受傷 {i} 人")
    return "、".join(parts)


def build_summary_river(river_levels: list) -> str:
    """壹.五「河川水位」一行摘要。逐站比較最高水位≥警戒值算達警戒站數。

    ⚠ DB 未分縣管/中央管（人工版壹.五寫「縣管」），此處據 DB 站點如實陳述、不宣稱縣管。
    """
    if not river_levels:
        return "未提供河川水位資料，待確認"
    hit: list[str] = []
    incomplete = False
    for r in river_levels:
        try:
            from math import isfinite
            level, threshold = float(r.get("最高水位")), float(r.get("警戒值"))
            if not (isfinite(level) and isfinite(threshold)):
                incomplete = True
                continue
            if level >= threshold:
                hit.append(f"{r.get('河川名稱') or ''}{r.get('水位站名稱') or ''}")
        except (ValueError, TypeError):
            incomplete = True
            continue
    if not hit:
        return "水位或警戒值資料不完整，待確認" if incomplete else "已提供測站均未達警戒水位"
    suffix = "；另有測站資料不完整，待確認" if incomplete else ""
    if len(hit) == 1:
        return f"{hit[0]}達警戒水位（詳見參、三）{suffix}"
    return f"{hit[0]}等 {len(hit)} 站達警戒水位（詳見參、三）{suffix}"


def build_summary_shelter(evacuation_rows: list, shelter_rows: list,
                          evac_freetext: str = "", evac_unit: str = "",
                          shelter_freetext: str = "", shelter_unit: str = "",
                          *, conflicts: list | None = None) -> str:
    """壹.七「疏散收容人數」一行摘要。撤離 Σ預計/Σ累計；收容 處數＋Σ合計（男/女）。

    雙軌：結構表 Σ累計撤離／Σ收容 與自由文字「撤離共N位」「收容共N人」不一致 → 兩數並陳，
    並在 conflicts（呼叫端給 list 時）逐筆追加結構化旗標（高敏感，必人工確認）。
    """
    parts: list[str] = []
    if evacuation_rows:
        predict = sum(_to_int(r.get("預計撤離")) for r in evacuation_rows)
        done = sum(_to_int(r.get("累計撤離")) for r in evacuation_rows)
        if predict or done:
            dual = _dual_source("撤離", "人", done, evac_freetext, evac_unit,
                                r"撤離(?:人數)?共\s*([\d,]+)\s*[位人]", topic="evacuation")
            if dual:
                parts.append(dual["text"])
                if conflicts is not None:
                    conflicts.append(dual["conflict"])
            else:
                parts.append(f"應撤離 {predict} 人、已撤離 {done} 人")
    if shelter_rows:
        people = sum(_to_int(r.get("收容合計")) for r in shelter_rows)
        men = sum(_to_int(r.get("收容男")) for r in shelter_rows)
        women = sum(_to_int(r.get("收容女")) for r in shelter_rows)
        dual = _dual_source("收容", "人", people, shelter_freetext, shelter_unit,
                            r"收容(?:人數)?(?:共|計)\s*([\d,]+)\s*人", topic="shelter")
        if dual:
            parts.append(dual["text"])
            if conflicts is not None:
                conflicts.append(dual["conflict"])
        else:
            parts.append(
                f"開設 {len(shelter_rows)} 處收容所、收容 {people} 人（{men} 男 {women} 女）")
    return "；".join(parts)


# 警戒區域劃設關鍵詞：DB 無專屬結構表，承辦把警戒劃設打進「重要即時訊息」自由文字
# （山陀兒實測：警戒段落首見於 10/03 08:43，故早於該時的報次 as-of-cutoff 仍為「無」）。
_WARN_ZONE_KW = ("特劃定本縣", "限制或禁止人民進入", "公告撤除本縣", "禁止人民進入")


def build_warning_zone(tables: dict, header_id: int, cutoff_cmp: str) -> str:
    """肆.二／壹「警戒區域劃設」（純字串）。

    DB 無專屬結構表；承辦把警戒劃設打進「重要即時訊息」自由文字。掃 ≤cutoff 的重要即時訊息，
    取含警戒關鍵詞的最新一筆，從多段訊息（如「1、…一級開設\\n2、…特劃定本縣…」）抽出含關鍵詞
    那段、去掉前導項次號。無（報次早於承辦輸入）→ ""（composer 印「無」，如實 as-of-cutoff）。
    """
    rows = _eventdetail_asof(tables, header_id, cutoff_cmp, {"重要即時訊息"})
    hit = ""
    for r in rows:
        c = clean_content(r.get("content"))
        if any(k in c for k in _WARN_ZONE_KW):
            hit = c
    if not hit:
        return ""
    for seg in hit.split("\n"):
        if any(k in seg for k in _WARN_ZONE_KW):
            return re.sub(r"^\d+[、.]\s*", "", seg).strip()
    return hit


def build_opening_narrative(state: dict) -> Optional[str]:
    """壹開頭概述段（**規則生成、確定性**；數字與本文一致，不交 LLM、不杜撰）。

    串接已算好的結構化摘要（應變中心層級／電力／傷亡／河川／撤離收容）成一段散文，
    與壹各子節、陸/伍本文同源同數字（不會出現「開頭 2763 vs 本文 969」的矛盾）。
    無任何可述內容 → 回 None（composer 不渲染開頭段）。
    """
    parts: list[str] = []
    es = state.get("emergency_setup") or []
    l1 = next((r for r in es if r.get("類別") == "一級開設"), None)
    if l1 and (l1.get("成立數") or "0") != "0":
        parts.append(f"本縣災害應變中心一級開設，計 {l1['成立數']} 鄉鎮市成立應變中心")
    e = state.get("electricity") or {}
    a = (e.get("影響數目") or "0").strip() or "0"
    if e and a != "0":
        f = (e.get("尚待修復") or "0").strip() or "0"
        # 雙軌：台電自由文字「仍停電N戶」≠ 結構表尚待修復 → 並陳（待人工確認），與壹.二同口徑。
        ft = state.get("power_ft") or ""
        m = re.search(r"仍停電\s*([\d,]+)\s*戶", ft)
        if m and int(m.group(1).replace(",", "")) != _to_int(f):
            seg = _ft_sentence(ft, m.group(0))
            unit = state.get("power_unit") or ""
            src = f"自由文字（{unit}）" if unit else "自由文字"
            parts.append(
                f"曾停電 {a} 戶（結構表仍停電 {f} 戶；{src}{seg}，資料來源落差待人工確認）")
        else:
            tail = "、現已全數復電" if f == "0" else f"、仍停電 {f} 戶"
            parts.append(f"曾停電 {a} 戶{tail}")
    cas = (state.get("summary_casualty") or "").strip()
    if cas:
        parts.append(cas)
    riv = (state.get("summary_river") or "").strip()
    if riv and "尚無" not in riv:
        parts.append(riv.split("（")[0])
    sh = (state.get("summary_shelter") or "").strip()
    if sh:
        parts.append(sh)
    if not parts:
        return None
    return "；".join(parts) + "。各應變單位持續投入防救災工作。"


# ── 證據組裝 ────────────────────────────────────────────────────

def build_evidence(
    tables: dict, header_id: int, cutoff_iso: str,
    *, dedup_latest: bool = True,
    source_system: str = "TTFD_BOARD_TSV",
    source_mode: str = "fallback",
    source_locator: str = "board_export/*.txt",
    workflow_run_id: str = "",
) -> list[dict]:
    """組某截止時間的 raw_evidence（災情 + 風速 + 雨量），全部 as-of-cutoff。

    Args:
        header_id: eventheader.id（過濾 eventdetail）。
        cutoff_iso: 報次時間（ISO）；只取 addtime ≤ 此時間的災情，天氣取 ≤ 此時間最新快照。
        dedup_latest: True → 同 (type_id, unit_id) 只留 addtime 最新一筆（鏡像看板最新狀態回放）；
                      False → 保留全部逐筆。
    """
    type_by_id = {str(r["id"]): r.get("type") or "" for r in tables["eventtype"]}
    unit_by_id = {str(r["id"]): r.get("unit") or "" for r in tables["unit"]}

    cutoff_cmp = cutoff_iso[:19].replace("T", " ")  # 與 addtime 'YYYY-MM-DD HH:MM:SS' 字串可比

    details = [
        r for r in tables["eventdetail"]
        if str(r.get("header_id")) == str(header_id)
        and (r.get("addtime") or "") <= cutoff_cmp
    ]
    details.sort(key=lambda r: (r.get("addtime") or ""))

    if dedup_latest:
        latest: dict = {}
        for r in details:
            latest[(r.get("type_id"), r.get("unit_id"))] = r
        details = sorted(latest.values(), key=lambda r: (r.get("addtime") or ""))

    evidence: list[dict] = []
    for r in details:
        evidence.append({
            "source_type": "Fire_Dept_Scraper",
            "source": _source_descriptor(
                "eventdetail", r, "content", cutoff_iso=cutoff_iso,
                source_system=source_system, source_mode=source_mode,
                source_locator=source_locator, workflow_run_id=workflow_run_id,
            ),
            "content": {
                "category": type_by_id.get(str(r.get("type_id")), ""),
                "department": unit_by_id.get(str(r.get("unit_id")), ""),
                "content": clean_content(r.get("content")),
                "township": "",
            },
        })

    # 天氣 as-of-cutoff：分別取最新一筆風快照與雨快照（不同 statusheader）。
    wind_sid, rain_sid = _latest_weather_sids(tables, header_id, cutoff_cmp)
    if wind_sid is not None:
        for r in tables["wind"]:
            if str(r.get("statusheader_id")) == wind_sid:
                c = _wind_content(r)
                if c:
                    evidence.append({
                        "source_type": "CWA_API", "content": c,
                        "source": _source_descriptor(
                            "wind", r, "level", cutoff_iso=cutoff_iso,
                            source_system=source_system, source_mode=source_mode,
                            source_locator=source_locator, workflow_run_id=workflow_run_id,
                        ),
                    })
    if rain_sid is not None:
        for r in tables["rain"]:
            if str(r.get("statusheader_id")) == rain_sid:
                c = _rain_content(r)
                if c:
                    evidence.append({
                        "source_type": "CWA_API", "content": c,
                        "source": _source_descriptor(
                            "rain", r, "quantity", cutoff_iso=cutoff_iso,
                            source_system=source_system, source_mode=source_mode,
                            source_locator=source_locator, workflow_run_id=workflow_run_id,
                        ),
                    })

    return evidence


def _source_descriptor(
    table: str, row: dict, field: str, *, cutoff_iso: str,
    source_system: str, source_mode: str, source_locator: str,
    workflow_run_id: str = "",
) -> dict:
    """將實際採用的看板 row/column 轉為 SourceDescriptor-compatible dict。"""
    observed = row.get("addtime") or row.get("indate") or cutoff_iso
    record_id = row.get("id")
    if record_id in (None, ""):
        record_id = f"sid-{row.get('statusheader_id') or 'none'}"
    fallback_reason = None
    if source_mode == "fallback":
        fallback_reason = "看板 DB 不可用，使用同版 TSV 快照"
    return {
        "source_system": source_system,
        "source_mode": source_mode,
        "source_locator": source_locator,
        "source_field": f"{table}.{field}",
        "source_record_id": f"{table}#{record_id}",
        "observation_time": _to_iso(str(observed)) or cutoff_iso,
        # 回放/測試（無 workflow_run_id）固定用報次時間，確保同一來源快照可重現；
        # 正式 pipeline 帶 run id 時才記實際抓取時間。
        "fetched_at": now_taipei().isoformat() if workflow_run_id else cutoff_iso,
        "fallback_reason": fallback_reason,
        "workflow_run_id": workflow_run_id,
    }


def build_value_source_registry(
    tables: dict, state: dict, header_id: int, cutoff_iso: str, *,
    source_system: str = "TTFD_BOARD_TSV", source_mode: str = "fallback",
    source_locator: str = "board_export/*.txt", workflow_run_id: str = "",
) -> dict[str, dict]:
    """建立 report table cell -> DB table/row/column 的精確索引。

    key 為 ``table_id|rendered_row_index|report_column``；value 是完整 SourceDescriptor。
    row index 只負責定位本次渲染列，真正可稽核的 row identity 是 descriptor 內的
    ``source_record_id``。找不到原始列就不建索引，讓下游 fail closed。
    """
    cutoff_cmp = cutoff_iso[:19].replace("T", " ")
    valid_sids = {
        str(r.get("id")): (r.get("indate") or "")
        for r in tables.get("statusheader", [])
        if str(r.get("eventheader_id")) == str(header_id)
        and (r.get("indate") or "") <= cutoff_cmp
    }
    registry: dict[str, dict] = {}

    def candidates(table: str) -> list[dict]:
        rows = []
        for raw in tables.get(table, []):
            if table == "eventdetail":
                if str(raw.get("header_id")) != str(header_id) or (raw.get("addtime") or "") > cutoff_cmp:
                    continue
                order = raw.get("addtime") or ""
            else:
                sid = str(raw.get("statusheader_id"))
                if sid not in valid_sids:
                    continue
                order = valid_sids[sid]
            rows.append((order, raw))
        rows.sort(key=lambda item: item[0])
        return [raw for _order, raw in rows]

    def same(left, right) -> bool:
        return str(left or "").strip() == str(right or "").strip()

    def add_rows(table_id: str, state_key: str, raw_table: str,
                 field_map: dict[str, str], key_map: dict[str, str]) -> None:
        raw_rows = candidates(raw_table)
        for row_index, display in enumerate(state.get(state_key) or []):
            if any(display.get(key) in (None, "") for key in key_map):
                continue
            matched = [raw for raw in raw_rows if all(
                same(display.get(display_key), raw.get(raw_key))
                for display_key, raw_key in key_map.items()
            )]
            if not matched:
                continue
            raw = matched[-1]
            for report_column, raw_field in field_map.items():
                # 空欄被 composer 轉成 0 時不是「DB 中明確記載的 0」。不建索引，
                # 讓該格以 no_data/unsourced fail closed。
                if raw.get(raw_field) in (None, ""):
                    continue
                registry[f"{table_id}|{row_index}|{report_column}"] = _source_descriptor(
                    raw_table, raw, raw_field, cutoff_iso=cutoff_iso,
                    source_system=source_system, source_mode=source_mode,
                    source_locator=source_locator, workflow_run_id=workflow_run_id,
                )

    add_rows("river_levels", "river_levels", "river",
             {"警戒值": "low", "最高水位": "height"},
             {"河川名稱": "name", "水位站名稱": "station"})
    add_rows("flooding", "flooding", "floodview",
             {"淹水": "over", "已退": "recovered", "退水中": "recovering", "備註": "remark"},
             {"區域": "area"})
    # Match the same snapshot used by build_water_rows, including joined unit
    # and remark. Equal counts alone cannot distinguish two different units.
    water_sid = _latest_snapshot_sid(tables, header_id, cutoff_cmp, "water")
    water_raw = [r for r in candidates("water") if str(r.get("statusheader_id")) == water_sid]
    units = {str(u.get("id")): u for u in tables.get("unit", [])}
    for row_index, display in enumerate(state.get("water_facility") or []):
        matched = [r for r in water_raw
                   if same(display.get("影響戶數"), r.get("affect"))
                   and same(display.get("已修復"), r.get("repaired"))
                   and same(display.get("待修復"), r.get("forrepaire"))
                   and same(display.get("說明"), r.get("remark"))
                   and same(display.get("單位別"), units.get(str(r.get("unit_id")), {}).get("unit"))]
        if len(matched) != 1:
            continue
        raw = matched[0]
        unit = units.get(str(raw.get("unit_id")))
        if unit and str(unit.get("unit") or "").strip():
            descriptor = _source_descriptor(
                "unit", unit, "unit", cutoff_iso=cutoff_iso, source_system=source_system,
                source_mode=source_mode, source_locator=source_locator, workflow_run_id=workflow_run_id)
            descriptor["joined_from"] = {"source_record_id": f"water#{raw.get('id')}", "source_field": "water.unit_id"}
            registry[f"water_facility|{row_index}|單位別"] = descriptor
        for col, fld in (("影響戶數", "affect"), ("已修復", "repaired"),
                         ("待修復", "forrepaire"), ("說明", "remark")):
            if raw.get(fld) in (None, ""):
                continue
            registry[f"water_facility|{row_index}|{col}"] = _source_descriptor(
                "water", raw, fld, cutoff_iso=cutoff_iso, source_system=source_system,
                source_mode=source_mode, source_locator=source_locator,
                workflow_run_id=workflow_run_id)
    add_rows("evacuation_rows", "evacuation_rows", "evacuation",
             {"鄉鎮市": "country", "村里": "village", "地點": "point", "預計撤離": "predict", "實際撤離": "real",
              "累計撤離": "total", "撤離時間": "dotime", "收容處所": "house", "備註": "remark"},
             {"鄉鎮市": "country", "村里": "village"})
    add_rows("shelter_rows", "shelter_rows", "shelter",
             {"鄉鎮市": "country", "收容場所": "house", "收容男": "accept_m", "收容女": "accept_w", "收容合計": "accept_total",
              "聯絡人": "contact", "聯絡電話": "phone"},
             {"鄉鎮市": "country", "收容場所": "house"})
    add_rows("casualty_rows", "casualty_rows", "casualties",
             {"死亡（人）": "death", "失蹤（人）": "missing", "受傷（人）": "injured", "備註": "remark"},
             {"鄉鎮市別": "country"})
    # Text identity requires the actual snapshot and a unique complete row,
    # not just a town appearing in some earlier report.
    casualty_sid = _latest_snapshot_sid(tables, header_id, cutoff_cmp, "casualties")
    for row_index, display in enumerate(state.get("casualty_rows") or []):
        matched = [raw for raw in candidates("casualties")
                   if str(raw.get("statusheader_id")) == casualty_sid
                   and same(display.get("鄉鎮市別"), raw.get("country"))
                   and same(display.get("備註"), raw.get("remark"))
                   and all(display.get(col) == _to_int(raw.get(field))
                           for col, field in (("死亡", "death"), ("失蹤", "missing"), ("受傷", "injured")))]
        if len(matched) == 1 and matched[0].get("id") and str(display.get("鄉鎮市別") or "").strip():
            registry[f"casualty_rows|{row_index}|鄉鎮市別"] = _source_descriptor(
                "casualties", matched[0], "country", cutoff_iso=cutoff_iso,
                source_system=source_system, source_mode=source_mode,
                source_locator=source_locator, workflow_run_id=workflow_run_id)
    # 柒章固定依 16 鄉鎮順序渲染，不能沿用 rescue 的更新時間順序當 row_index。
    # 欄名也必須用報告實際 header（消防(人)），不是 state key（消防人）。
    rescue_fields = {
        "受困(人)": "trap", "搶救(人)": "victims", "送水(次)": "water",
        "消防(人)": "fire1_p", "消防(車)": "fire1_c",
        "義消(人)": "fire2_p", "義消(車)": "fire2_c",
        "民間(人)": "rescue_p", "民間(車)": "rescue_c",
        "警察(人)": "police1_p", "警察(車)": "police1_c",
        "義警(人)": "police2_p", "義警(車)": "police2_c",
        "民防(人)": "folk_p", "民防(車)": "folk_c",
        "國軍(人)": "army_p", "國軍(車)": "army_c",
        "海巡(人)": "other", "海巡(車)": "other",
    }

    def norm_township(value) -> str:
        return str(value or "").strip().replace("台", "臺").replace("金鋒", "金峰")

    rescue_raw = candidates("rescue")
    displayed_towns = {
        norm_township(row.get("鄉鎮市"))
        for row in (state.get("equipment_dispatch") or []) if isinstance(row, dict)
    }
    for row_index, town in enumerate(_TAITUNG_TOWNSHIPS):
        if town not in displayed_towns:
            continue  # 此格是 composer 的 0 骨架，不可借別列來源。
        matched = [raw for raw in rescue_raw if norm_township(raw.get("country")) == town]
        if not matched:
            continue
        raw = matched[-1]
        for report_column, raw_field in rescue_fields.items():
            if raw_field == "other":
                pattern = _HAIXUN_P if report_column == "海巡(人)" else _HAIXUN_C
                if not pattern.search(str(raw.get("other") or "")):
                    continue
            elif raw.get(raw_field) in (None, ""):
                continue
            registry[f"equipment_dispatch|{row_index}|{report_column}"] = _source_descriptor(
                "rescue", raw, raw_field, cutoff_iso=cutoff_iso,
                source_system=source_system, source_mode=source_mode,
                source_locator=source_locator, workflow_run_id=workflow_run_id,
            )
    add_rows("traffic_incidents", "traffic_incidents", "eventdetail",
             {"內容": "content"}, {"_source_record_id": "id"})
    for row_index, display in enumerate(state.get("traffic_incidents") or []):
        raw_id = display.get("_source_record_id")
        matched = [raw for raw in candidates("eventdetail") if raw_id not in (None, "")
                   and same(raw_id, raw.get("id"))]
        if len(matched) != 1:
            continue
        raw = matched[0]
        if not same(display.get("內容"), clean_content(raw.get("content"))):
            continue
        joined_units = [unit for unit in tables.get("unit", [])
                        if str(unit.get("id")) == str(raw.get("unit_id"))]
        if len(joined_units) != 1:
            continue
        unit = joined_units[0]
        if not str(unit.get("unit") or "").strip() or not same(display.get("來源單位"), unit.get("unit")):
            continue
        descriptor = _source_descriptor(
            "unit", unit, "unit", cutoff_iso=cutoff_iso, source_system=source_system,
            source_mode=source_mode, source_locator=source_locator, workflow_run_id=workflow_run_id)
        descriptor["joined_from"] = {"source_record_id": f"eventdetail#{raw_id}", "source_field": "eventdetail.unit_id"}
        registry[f"traffic_incidents|{row_index}|來源單位"] = descriptor

    # 土石流分黃/紅兩張表，report row index 仍是合併後索引。
    for row_index, display in enumerate(state.get("debris_flow") or []):
        raw_table = "stoneyellow" if display.get("警戒色") == "黃色" else "stonered"
        matched = [r for r in candidates(raw_table)
                   if same(display.get("鄉鎮市"), r.get("country"))
                   and same(display.get("村里"), r.get("village"))]
        if matched:
            registry[f"debris_flow|{row_index}|數量"] = _source_descriptor(
                raw_table, matched[-1], "number", cutoff_iso=cutoff_iso,
                source_system=source_system, source_mode=source_mode,
                source_locator=source_locator, workflow_run_id=workflow_run_id)

    # 單列／規則衍生表：保留實際被採用的 raw row id，欄位仍精確到原欄。
    electricity_raw = candidates("electricity")
    if electricity_raw and state.get("electricity"):
        e = state["electricity"]
        matched = [r for r in electricity_raw
                   if same(e.get("影響數目"), r.get("affect"))
                   and same(e.get("搶修完成"), r.get("repaired"))
                   and same(e.get("尚待修復"), r.get("forrepaire"))]
        raw = matched[-1] if matched else None
        if raw is None:
            electricity_raw = []
    if electricity_raw and state.get("electricity"):
        for col, fld in (("影響數目", "affect"), ("搶修完成（戶、處）", "repaired"),
                         ("尚待修復（戶、處）", "forrepaire"), ("備註", "remark")):
            if raw.get(fld) in (None, ""):
                continue
            registry[f"lifeline_rows|0|{col}"] = _source_descriptor(
                "electricity", raw, fld, cutoff_iso=cutoff_iso,
                source_system=source_system, source_mode=source_mode,
                source_locator=source_locator, workflow_run_id=workflow_run_id)

    mount_sid = _latest_snapshot_sid(tables, header_id, cutoff_cmp, "mountcontact")
    mount_raw = [r for r in tables.get("mountcontact", [])
                 if str(r.get("statusheader_id")) == str(mount_sid)]
    if mount_raw and state.get("climbing_liaison"):
        raw = max(mount_raw, key=lambda r: sum(1 for v in r.values() if str(v or "").strip()))
        pairs = (("未上山", "adviseout"), ("已入山", "advisein"),
                 ("已下山", "contactouted"), ("正下山", "contactouting"),
                 ("就地避難", "contactlocal"), ("尚未聯繫", "contactno"))
        for row_index, (_label, prefix) in enumerate(pairs):
            for col, suffix in (("件次", "_t"), ("人數", "_p")):
                if raw.get(prefix + suffix) in (None, ""):
                    continue
                registry[f"climbing_liaison|{row_index}|{col}"] = _source_descriptor(
                    "mountcontact", raw, prefix + suffix, cutoff_iso=cutoff_iso,
                    source_system=source_system, source_mode=source_mode,
                    source_locator=source_locator, workflow_run_id=workflow_run_id)

    city_sid = _latest_snapshot_sid(tables, header_id, cutoff_cmp, "citycenter")
    city_raw = [r for r in tables.get("citycenter", [])
                if str(r.get("statusheader_id")) == str(city_sid)]
    if city_raw and state.get("emergency_setup"):
        raw = max(city_raw, key=lambda r: sum(len(_split_townships(r.get(c)))
                                              for c in ("level1_city", "level2_city", "level3_city")))
        fields = ("level1_city", "level2_city", "level3_city", "level1_city,level2_city,level3_city")
        for row_index, fld in enumerate(fields):
            registry[f"emergency_setup|{row_index}|成立數"] = _source_descriptor(
                "citycenter", raw, fld, cutoff_iso=cutoff_iso,
                source_system=source_system, source_mode=source_mode,
                source_locator=source_locator, workflow_run_id=workflow_run_id)
        # Save original collection inputs, not merely the rendered township list.
        score = lambda r: sum(len(_split_townships(r.get(c))) for c in fields[:3])
        winners = [r for r in city_raw if score(r) == score(raw)]
        if len(winners) == 1 and raw.get('id'):
            groups = [_split_townships(raw.get(field)) for field in fields[:3]]
            flat = [town for group in groups for town in group]
            original_flat = [part.strip() for field in fields[:3]
                             for part in (raw.get(field) or '').split('、') if part.strip()]
            # Conflicting levels, unknown townships and duplicates need review.
            if len(original_flat) == len(set(original_flat)) and all(t in _TAITUNG_TOWNSHIPS for t in flat):
                expected = build_emergency_setup(tables, header_id, cutoff_cmp)
                if state['emergency_setup'] == expected:
                    for index, display in enumerate(expected):
                        descriptor = _source_descriptor(
                            'citycenter', raw, fields[index], cutoff_iso=cutoff_iso,
                            source_system=source_system, source_mode=source_mode,
                            source_locator=source_locator, workflow_run_id=workflow_run_id)
                        descriptor.update(derived_value=display['鄉鎮市名稱'],
                                          input_values={field: raw.get(field) for field in fields[:3]},
                                          rule='臺東縣16鄉鎮扣除三個開設層級' if index == 3 else '同一來源欄位拆分鄉鎮、保留順序')
                        registry[f'emergency_setup|{index}|鄉鎮市名稱'] = descriptor

    fisherman_sid = _latest_snapshot_sid(tables, header_id, cutoff_cmp, "fisherman")
    fisherman_raw = [r for r in tables.get("fisherman", [])
                     if str(r.get("statusheader_id")) == str(fisherman_sid)]
    if fisherman_raw and state.get("fisher_relocation"):
        registry["text|fisher_relocation"] = _source_descriptor(
            "fisherman", fisherman_raw[-1], "total", cutoff_iso=cutoff_iso,
            source_system=source_system, source_mode=source_mode,
            source_locator=source_locator, workflow_run_id=workflow_run_id)

    # 自由文字欄位以實際內容反查 eventdetail row；沒有精確內容命中就不建來源。
    event_rows = candidates("eventdetail")
    for field in ("warning_zone", "traffic_summary", "summary_power", "summary_casualty", "summary_shelter"):
        value = str(state.get(field) or "").strip()
        matched = [r for r in event_rows if value and value in clean_content(r.get("content"))]
        if matched:
            registry[f"text|{field}"] = _source_descriptor(
                "eventdetail", matched[-1], "content", cutoff_iso=cutoff_iso,
                source_system=source_system, source_mode=source_mode,
                source_locator=source_locator, workflow_run_id=workflow_run_id)
    return registry


def build_state(
    tables: dict, event: str, seq: int, *, dedup_latest: bool = True,
    header_id: Optional[int] = None,
    source_system: str = "TTFD_BOARD_TSV",
    source_mode: str = "fallback",
    source_locator: str = "board_export/*.txt",
    workflow_run_id: str = "",
    compare_sources: bool = True,
    data_cutoff: Optional[datetime] = None,
) -> dict:
    """組單一報次的 compose_markdown state。seq 不存在時 raise IndexError。

    header_id 給定時跳過 resolve_event 字串比對（避免同名事件解析到別場）。
    快速草稿可明確給 data_cutoff，以本次時間取數，原報次截止另存 board_report_cutoff。
    """
    if header_id is None:
        header_id = resolve_event(tables, event)
    cutoffs = report_cutoffs(tables, header_id)
    match = next((c for c in cutoffs if c[0] == seq), None)
    if match is None:
        raise IndexError(f"事件「{event}」無第 {seq} 報（共 {len(cutoffs)} 報）")
    _, _statusheader_id, cutoff_iso = match
    report_cutoff_iso = cutoff_iso
    if data_cutoff is not None:
        if data_cutoff.tzinfo is None:
            raise ValueError("data_cutoff 必須包含時區")
        cutoff_iso = data_cutoff.astimezone(TZ_TAIPEI).isoformat()
    cutoff_cmp = cutoff_iso[:19].replace("T", " ")
    evidence = build_evidence(
        tables, header_id, cutoff_iso, dedup_latest=dedup_latest,
        source_system=source_system, source_mode=source_mode,
        source_locator=source_locator, workflow_run_id=workflow_run_id,
    )
    equipment_dispatch = build_equipment_dispatch(tables, header_id, cutoff_cmp)
    emergency_setup = build_emergency_setup(tables, header_id, cutoff_cmp)
    river_levels = build_river_levels(tables, header_id, cutoff_cmp)
    debris_flow = build_debris_flow(tables, header_id, cutoff_cmp)
    evacuation_rows = build_evacuation_rows(tables, header_id, cutoff_cmp)
    shelter_rows = build_shelter_rows(tables, header_id, cutoff_cmp)
    casualty_rows = build_casualty_rows(tables, header_id, cutoff_cmp)
    climbing_liaison = build_climbing_liaison(tables, header_id, cutoff_cmp)
    fisher_relocation = build_fisher_relocation(tables, header_id, cutoff_cmp)
    flooding = build_floodview_rows(tables, header_id, cutoff_cmp)
    water_facility = build_water_rows(tables, header_id, cutoff_cmp)
    water_facility_notices = [] if water_facility else build_water_facility_notices(
        tables, header_id, cutoff_iso, source_system=source_system,
        source_mode=source_mode, source_locator=source_locator,
        workflow_run_id=workflow_run_id,
    )
    electricity = build_electricity(tables, header_id, cutoff_cmp)
    traffic_incidents = build_traffic_incidents(tables, header_id, cutoff_cmp)
    # 雙軌取數：抓各主題承辦自由文字最新一筆，供 summary 與結構表比對（不一致則兩數並陳）。
    evac_ft, evac_unit = _latest_freetext(tables, header_id, cutoff_cmp, "疏散撤離")
    shelter_ft, shelter_unit = _latest_freetext(tables, header_id, cutoff_cmp, "收容安置")
    power_ft, power_unit = _latest_freetext(tables, header_id, cutoff_cmp, "維生管線(電力)")
    telecom_ft, telecom_unit = _latest_freetext(tables, header_id, cutoff_cmp, "維生管線(通訊)")
    casualty_ft, casualty_unit = _latest_freetext(tables, header_id, cutoff_cmp, "人員傷亡")
    if not compare_sources:
        # Layout-only draft: retain structural values without cross-source discrepancy checks.
        evac_ft = shelter_ft = power_ft = casualty_ft = ""
    # 衝突旗標收集（E008）：三個 summary builder 偵測到雙軌落差時逐筆 append；
    # 開頭概述段與 composer 備註同 topic 同數字，不另記（以 summary 為單一記錄點）。
    source_conflicts: list[dict] = []
    state = {
        "run_id": event,
        "report_seq": seq,
        "d_state_vector": {"timestamp": cutoff_iso},
        "compiled_time": cutoff_iso,
        "board_report_cutoff": report_cutoff_iso,
        "work_school": "",
        "raw_evidence": evidence,
        "equipment_dispatch": equipment_dispatch,
        "emergency_setup": emergency_setup,
        "river_levels": river_levels,
        "debris_flow": debris_flow,
        "evacuation_rows": evacuation_rows,
        "shelter_rows": shelter_rows,
        "casualty_rows": casualty_rows,
        "climbing_liaison": climbing_liaison,
        "fisher_relocation": fisher_relocation,
        "flooding": flooding,
        "water_facility": water_facility,
        "water_facility_notices": water_facility_notices,
        "support_notices": build_support_notices(
            tables, header_id, cutoff_iso, source_system=source_system,
            source_mode=source_mode, source_locator=source_locator,
            workflow_run_id=workflow_run_id,
        ),
        "electricity": electricity,
        # 陸.三 交通災情（道路逐單位明細）+ 壹.六 交通一行摘要（道路處數＋大眾運輸分項）。
        "traffic_incidents": traffic_incidents,
        "traffic_summary": build_traffic_summary(tables, header_id, cutoff_cmp),
        # 壹章一行式摘要（規則算自結構表；warning_zone 不設＝DB 無料 → composer 印「無」）。
        # 電力自由文字（台電打字）供壹開頭概述段也套雙軌（與壹.二同口徑）。
        "power_ft": power_ft,
        "power_unit": power_unit,
        "summary_power": build_summary_power(
            electricity, water_facility, power_ft, power_unit,
            conflicts=source_conflicts,
            telecom_freetext=telecom_ft, telecom_unit=telecom_unit),
        "summary_casualty": build_summary_casualty(
            casualty_rows, casualty_ft,
            casualty_unit=casualty_unit, conflicts=source_conflicts),
        "summary_river": build_summary_river(river_levels),
        # 警戒區域劃設：DB 無結構表，從「重要即時訊息」自由文字抽警戒劃設段（無→""→composer 印「無」）。
        "warning_zone": build_warning_zone(tables, header_id, cutoff_cmp),
        "summary_shelter": build_summary_shelter(
            evacuation_rows, shelter_rows,
            evac_ft, evac_unit, shelter_ft, shelter_unit,
            conflicts=source_conflicts),
        # 衝突標示旗標：雙軌落差的結構化留存，
        # 供 board_replay 落 run_alarms(E008) 與 A6 payload；composer 不吃此鍵、正文不變。
        "source_conflicts": source_conflicts,
        # 案件管制：DB 無 EMIC 案號/結案狀態，逐列無法對齊 → 鏡像後期人工版
        # 「只報總數＋詳如附件」實務，統一印單行彙總、不列逐案表格（6-D 已知限制）。
        "case_control_summary": "未結案件詳如附件",
    }
    state["_value_source_registry"] = build_value_source_registry(
        tables, state, header_id, cutoff_iso,
        source_system=source_system, source_mode=source_mode,
        source_locator=source_locator, workflow_run_id=workflow_run_id,
    )
    return state


@dataclass(frozen=True)
class EocOpenStatus:
    """災情看板目前的應變中心開設狀態。"""

    is_open: bool
    event_id: int | None = None
    event_title: str | None = None
    top_level: str | None = None
    latest_report_iso: str | None = None


def _latest_event_row(events: list[dict]) -> Optional[dict]:
    """eventheader 列表 → 最新一場事件列；空列表回 None（addtime 最新優先、退 id 最大）。"""
    if not events:
        return None
    events_with_addtime = [
        row for row in events if (row.get('addtime') or '').strip()
    ]
    if events_with_addtime:
        return max(
            events_with_addtime,
            key=lambda row: (
                row.get('addtime') or '',
                int(row.get('id') or 0),
            ),
        )
    return max(events, key=lambda row: int(row.get('id') or 0))


def build_current_disasters(tables: dict, limit: int = 50) -> list[dict]:
    """最新事件的「當前災情清單」（正式資料採集 A2 的 DB 主資料源，DEVLOG-044）。

    災情看板網頁（dspost/public）就是同顆 DB 的前台；本函式重建同一份
    「當前狀態」：最新事件的 eventdetail（header_id 鑰匙），每 (type_id,
    unit_id) 取 addtime 最新一筆（dedup 模式同 build_traffic_incidents），
    去空內容、addtime 降冪、上限 limit 筆。輸出對齊 /api/data disasters 形狀。
    """
    event = _latest_event_row(tables.get('eventheader', []))
    if event is None:
        return []
    header_id = str(event.get('id'))

    types = {str(r.get('id')): (r.get('type') or '').strip()
             for r in tables.get('eventtype', [])}
    units = {str(r.get('id')): (r.get('unit') or '').strip()
             for r in tables.get('unit', [])}

    rows = [r for r in tables.get('eventdetail', [])
            if str(r.get('header_id')) == header_id]
    rows.sort(key=lambda r: r.get('addtime') or '')
    latest: dict = {}  # (type_id, unit_id) -> row（升冪走訪 → 後者覆蓋＝最新）
    for r in rows:
        latest[(str(r.get('type_id')), str(r.get('unit_id')))] = r

    out: list[dict] = []
    for r in sorted(latest.values(), key=lambda r: r.get('addtime') or '', reverse=True):
        content = clean_content(r.get('content'))
        if not content:
            continue  # 承辦留空列
        out.append({
            'category': types.get(str(r.get('type_id')), '未分類'),
            'content': content,
            'department': units.get(str(r.get('unit_id')), '') or '未標註單位',
            'timestamp': (r.get('addtime') or '').strip(),
        })
    return out[:limit]


def latest_event_seq(tables: dict) -> Optional[tuple[str, int, int]]:
    """最新事件的最後一個報次 → (event_title, seq, header_id)；無事件/無報次回 None。

    與 eoc_open_status_from_tables 同一套「addtime 最新」選事件、
    報次取 report_cutoffs 的最大 seq（供正式資料 pipeline 補齊章節用）。
    """
    event = _latest_event_row(tables.get('eventheader', []))
    if event is None:
        return None
    header_id = int(event.get('id') or 0)
    title = (event.get('title') or '').strip()
    cutoffs = report_cutoffs(tables, header_id)
    if not cutoffs:
        return None
    seq = max(c[0] for c in cutoffs)
    return title, seq, header_id


def eoc_open_status_from_tables(
    tables: dict,
    *,
    now: datetime | None = None,
    stale_hours: float = 12,
) -> EocOpenStatus:
    """由已載入的 tables 判斷應變中心是否仍開設（is_eoc_open 的純函式核心，不連線）。"""
    event = _latest_event_row(tables.get('eventheader', []))
    if event is None:
        return EocOpenStatus(is_open=False)

    event_id = int(event['id'])
    event_title = (event.get('title') or '').strip() or None
    event_statuses = [
        row
        for row in tables.get('statusheader', [])
        if str(row.get('eventheader_id')) == str(event_id)
    ]
    if not event_statuses:
        return EocOpenStatus(False, event_id, event_title)

    latest_status = max(event_statuses, key=lambda row: row.get('indate') or '')
    latest_indate_text = latest_status.get('indate') or ''
    latest_indate = _parse_dt(latest_indate_text)
    latest_report_iso = _to_iso(latest_indate_text) if latest_indate else None
    if latest_indate is None:
        return EocOpenStatus(False, event_id, event_title)

    current = now or now_taipei()
    if current.tzinfo is None:
        current = current.replace(tzinfo=TZ_TAIPEI)
    latest_indate = latest_indate.replace(tzinfo=TZ_TAIPEI)
    if current - latest_indate > timedelta(hours=stale_hours):
        return EocOpenStatus(
            False,
            event_id,
            event_title,
            latest_report_iso=latest_report_iso,
        )

    sid = _latest_snapshot_sid(
        tables,
        event_id,
        latest_indate_text,
        'citycenter',
    )
    snapshot_rows = [
        row
        for row in tables.get('citycenter', [])
        if sid is not None and str(row.get('statusheader_id')) == str(sid)
    ]
    if not snapshot_rows:
        return EocOpenStatus(
            False,
            event_id,
            event_title,
            latest_report_iso=latest_report_iso,
        )
    levels = (
        ('level1_city', '一級'),
        ('level2_city', '二級'),
        ('level3_city', '三級'),
    )
    snapshot = max(
        snapshot_rows,
        key=lambda row: sum(
            len(_split_townships(row.get(column))) for column, _ in levels
        ),
    )
    top_level = next(
        (
            label
            for column, label in levels
            if _split_townships(snapshot.get(column))
        ),
        None,
    )
    return EocOpenStatus(
        top_level is not None,
        event_id,
        event_title,
        top_level,
        latest_report_iso,
    )


def is_eoc_open(
    db_url: str | None = None,
    *,
    now: datetime | None = None,
    stale_hours: float = 12,
) -> EocOpenStatus:
    """由最新事件的 citycenter 快照判斷應變中心是否仍開設。"""
    closed = EocOpenStatus(is_open=False)
    try:
        tables = load_tables_from_db(
            db_url,
            only=['eventheader', 'statusheader', 'citycenter'],
        )
        return eoc_open_status_from_tables(tables, now=now, stale_hours=stale_hours)
    except Exception as exc:
        print(
            f'[board_export] 無法判斷應變中心開設狀態，安全略過採集'
            f'（{type(exc).__name__}: {exc}）',
            file=sys.stderr,
        )
        return closed
