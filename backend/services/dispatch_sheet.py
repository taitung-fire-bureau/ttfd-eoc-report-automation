"""Read-only dispatch Sheet adapter. Blank cells are never inferred to be zero.

The operator explicitly selected this fixed source across events. The original
event title and observation time remain in the immutable acquisition snapshot.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import urllib.request
from pathlib import Path

from backend.utils.time_utils import now_taipei, TZ_TAIPEI
from datetime import datetime

# 公開版不內建任何機關試算表；請以環境變數指定（未設定時 Sheet 來源視為不可用，退回看板／EMIC）。
SHEET_ID = os.environ.get("EOC_DISPATCH_SHEET_ID", "")
GID = os.environ.get("EOC_DISPATCH_SHEET_GID", "0")
SHEET_NAME = "國軍"
# Zero-based columns, grounded in the actual three-row source header.
MAIN = {"受困(人)": 1, "搶救(人)": 2, "送水(次)": 3,
        "消防(人)": 7, "消防(車)": 8,
        "義消(人)": 11, "義消(車)": 12,
        "民間(人)": 14, "民間(車)": 15,
        "警察(人)": 20, "警察(車)": 21,
        "義警(人)": 23, "義警(車)": 24, "民防(人)": 25, "民防(車)": 26,
        "國軍(人)": 27, "國軍(車)": 28,
        "海巡(人)": 4, "海巡(車)": 5}
HEADERS = ["鄉鎮市", *MAIN]
SELECTED_COLUMNS = (0, *MAIN.values())


def selected_values(values):
    """Preserve original coordinates, but store only selected fields and metadata."""
    return [[value if (i < 21 and j in SELECTED_COLUMNS) or (i == 22 and j in (1, 4)) else None
             for j, value in enumerate(row[:32])]
            for i, row in enumerate(values[:23])]


def _cell(column, row):
    letters = ""
    column += 1
    while column:
        column, remainder = divmod(column - 1, 26)
        letters = chr(65 + remainder) + letters
    return f"{letters}{row}"


def parse_values(values, *, fetched_at=None, run_id=""):
    from backend.services.report_composer import TAITUNG_TOWNSHIPS
    now = fetched_at or now_taipei()
    values = selected_values(values)
    def at(row, col):
        value = values[row][col] if row < len(values) and col < len(values[row]) else None
        return "" if value is None else str(value).strip()
    # Refuse silently shifted columns or a different table.
    expected = {0: "鄉鎮市區別", 1: "受困人數(人)", 2: "搶救災民人數(人)", 3: "支援送水勤務(次)"}
    if any(at(1, col) != value for col, value in expected.items()):
        raise ValueError("人車裝備 Sheet 表頭已變更，請確認欄位對應")
    for col, name in {4: "東部分署", 7: "消防", 11: "義消", 14: "民間救難團體",
                      20: "警察", 23: "義警", 25: "民防", 27: "國軍"}.items():
        if not at(2, col).startswith(name):
            raise ValueError(f"人車裝備 Sheet 單位欄位已變更：{name}")
    for name, col in MAIN.items():
        if col < 4:
            continue
        expected_label = "車輛" if name.endswith("(車)") else "人員"
        if at(3, col) != expected_label:
            raise ValueError("人車裝備 Sheet 人／車／船／機欄位已變更")
    time_text = " ".join(at(i, j) for i in range(21, min(len(values), 25)) for j in range(5))
    match = re.search(r"(\d{2,4})/(\d{1,2})/(\d{1,2})\s+(\d{1,2}):(\d{2})", time_text)
    if not match:
        raise ValueError("人車裝備 Sheet 缺少可辨識的填報時間")
    year, month, day, hour, minute = map(int, match.groups())
    observed = datetime(year + 1911 if year < 1911 else year, month, day, hour, minute, tzinfo=TZ_TAIPEI)
    digest = hashlib.sha256(json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    url = f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit#gid={GID}"
    def source(col, row):
        return {"source_system": "GOOGLE_SHEETS", "source_mode": "primary",
                "source_locator": url, "source_field": f"'{SHEET_NAME}'!{_cell(col, row)}",
                "source_record_id": f"{SHEET_ID}/{GID}/row-{row}/sha256-{digest}",
                "observation_time": observed.isoformat(), "fetched_at": now.isoformat(),
                "workflow_run_id": run_id}
    rows, seen = [], set()
    for i in range(4, min(21, len(values))):
        label = at(i, 0).replace("台", "臺").replace("金鋒", "金峰")
        if label not in (*TAITUNG_TOWNSHIPS, "總計") or label in seen:
            raise ValueError("人車裝備 Sheet 鄉鎮列缺漏或重複")
        seen.add(label)
        numbers = {}
        for col in MAIN.values():
            raw = at(i, col).replace(",", "")
            if raw and not re.fullmatch(r"\d+", raw):
                raise ValueError(f"人車裝備 Sheet {_cell(col, i+1)} 不是非負整數")
            numbers[col] = int(raw) if raw else None
        rows.append({"label": "來源總計" if label == "總計" else label,
                     "row": i + 1, "numbers": numbers,
                     "sources": {col: source(col, i+1) for col in MAIN.values()}})
    if seen != {*TAITUNG_TOWNSHIPS, "總計"}:
        raise ValueError("人車裝備 Sheet 未包含完整鄉鎮清單")
    rows.sort(key=lambda row: 99 if row["label"] == "來源總計" else TAITUNG_TOWNSHIPS.index(row["label"]))
    conflicts = []
    for name, col in MAIN.items():
        parts = [r["numbers"][col] for r in rows[:-1]]
        declared = rows[-1]["numbers"][col]
        if declared is not None and all(v is not None for v in parts) and sum(parts) != declared:
            conflicts.append({"field": name, "declared": declared, "sum": sum(parts), "column": col})
    return {"rows": rows, "sha256": digest, "source_title": at(0, 0),
            "observation_time": observed.isoformat(), "fetched_at": now.isoformat(),
            "conflicts": conflicts, "values": values}


def fetch_dispatch(*, run_id=""):
    url = f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/export?format=csv&gid={GID}"
    # urllib uses the Windows trust store; TLS verification remains enabled.
    with urllib.request.urlopen(url, timeout=20) as response:
        if "csv" not in response.headers.get("Content-Type", "").lower():
            raise ValueError("Google Sheet 未回傳 CSV，請確認分享讀取權限")
        raw = response.read(2_000_001)
    if len(raw) > 2_000_000:
        raise ValueError("Google Sheet 超過允許大小")
    values = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
    parsed = parse_values(values, run_id=run_id)
    from backend.services import db
    folder = Path(db.get_db_path()).parent / "source-snapshots" / "dispatch-sheet"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{parsed['sha256']}.json"
    try:
        with path.open("x", encoding="utf-8") as out:
            json.dump(parsed, out, ensure_ascii=False)
    except FileExistsError:
        stored = json.loads(path.read_text(encoding="utf-8"))
        if stored.get("values") != parsed["values"]:
            raise ValueError("人車裝備來源快照不一致")
    return parsed


def enrich_dispatch(state, board_meta=None):
    """出動人車（柒章）的第一順位來源：承辦人指定的 Google Sheet。

    來源政策（業務單位 2026-09-20 裁示）：**Sheet 主 → 看板 DB → EMIC A3**。
    這支在 `enrich_state_from_board()` 之後跑，所以進來時 state 裡已經有看板／EMIC
    這兩層跑完的結果（`equipment_dispatch` 或 `equipment_dispatch_county_total`），
    `board_meta["equipmentDispatchSource"]` 也已經是 `board`／`emic`／`none`。

    Sheet 讀得到 → `state["dispatch_sheet"]`，composer 一律優先用它（report_composer
    的三元式），看板那層的結果留在 state 裡不再進正文。
    Sheet 讀不到 → **保留看板／EMIC 那層的結果**，柒章照樣有內容。

    ⚠ 2026-09-20 修掉的行為：原本 except 分支會把 `equipment_dispatch` 與
    `equipment_dispatch_county_total` 一起 `pop` 掉、`equipmentDispatchSource` 寫死
    `none`。那等於「Sheet 一斷線，看板明明抓得到的鄉鎮明細也一起消失、柒章全 0」
    ——不是備援，是把備援砍掉。四個來源政策整合測試與兩個失敗注入情境長期紅燈
    也是同一個原因（Sheet 無條件覆蓋，連「兩來源都失效」的情境都拿到 google_sheet）。

    警示等級維持 **P3**（業務單位裁示）：不擋發布，但一定要讓承辦人看到。
    """
    if os.getenv("EOC_DISPATCH_SHEET", "on").lower() == "off":
        return
    meta = board_meta if board_meta is not None else {}
    try:
        data = fetch_dispatch(run_id=str(state.get("run_id") or ""))
        state["dispatch_sheet"] = data
        descriptor = data["rows"][0]["sources"][1]
        state.setdefault("report_sources", []).append({"item": "equipment_dispatch", "usage": "report", "source": descriptor})
        warnings = []
        if (now_taipei() - datetime.fromisoformat(data["observation_time"])).total_seconds() > 86400:
            warnings.append("人車裝備 Sheet 填報時間已逾一天，核准前請確認現況")
        for diff in data["conflicts"]:
            from backend.services.board_export import make_source_conflict
            conflict = make_source_conflict("equipment_dispatch", f"Google Sheet {diff['field']}總計與鄉鎮加總不一致",
                diff["declared"], diff["sum"], primary_source=data["rows"][-1]["sources"][diff["column"]],
                secondary_source=descriptor)
            conflict.update(requires_human_review=True, reason="保留來源總計，請洽填報單位訂正；未自行覆寫")
            state.setdefault("source_conflicts", []).append(conflict)
        if data["conflicts"]:
            warnings.extend(f"人車裝備 Sheet {d['field']}：來源總計 {d['declared']}，鄉鎮加總 {d['sum']}，請確認來源"
                            for d in data["conflicts"])
        meta.update(equipmentDispatchEmpty=False, equipmentDispatchSource="google_sheet")
        previous = [part for part in str(meta.get("warning") or "").split("；")
                    if part and not any(word in part for word in ("人車", "出動", "EMIC", "柒章", "鄉鎮明細"))]
        meta["warning"] = "；".join(previous + warnings) or None
        meta["sourceConflictCount"] = len(state.get("source_conflicts") or [])
        meta["requiresHumanReview"] = bool(warnings or state.get("source_conflicts"))
        if warnings:
            state.setdefault("active_errors", []).append({"code": "SHEET-DISPATCH-REVIEW", "severity": "P3",
                "class_": "B", "triggered_at": now_taipei().isoformat(), "resolved": False,
                "description": "；".join(warnings), "evidence_ids": [], "requires_human_review": True})
    except Exception as exc:
        state.pop("dispatch_sheet", None)
        # 讀不到 Sheet ≠ 沒有出動，也 ≠ 看板沒資料。**不要動看板／EMIC 那層的結果**
        # （`equipment_dispatch` / `equipment_dispatch_county_total` 一律原樣保留），
        # 否則第二順位來源明明有料卻被這裡刪掉，柒章會全 0。
        # 退到哪一層，看 **state 裡實際有什麼資料**，不看 meta 的標籤。
        # meta 只是上一層寫下的字串：這支若被呼叫兩次（第一次成功、第二次失敗），
        # meta 已經是 `google_sheet`，照它回退就會退到自己身上。
        # state 才是 composer 真正會拿去填柒章的東西。
        if state.get("equipment_dispatch"):
            fell_back_to, where = "board", "看板 DB"
        elif state.get("equipment_dispatch_county_total"):
            fell_back_to, where = "emic", "EMIC A3 縣級合計"
        else:
            fell_back_to, where = "none", None
        warning = (
            f"人車裝備 Google Sheet 讀取失敗（{type(exc).__name__}）；"
            + (f"柒章已改用{where}，請確認 Sheet 連線與來源格式"
               if where else "看板與 EMIC 亦無有效資料，本報標示未提供，請確認連線與來源格式")
        )
        meta.update(
            # 有鄉鎮明細才不算空；只有 EMIC 縣級合計或什麼都沒有時，柒章明細仍是空的
            equipmentDispatchEmpty=(fell_back_to != "board"),
            equipmentDispatchSource=fell_back_to,
            warning=warning,
        )
        meta["requiresHumanReview"] = True
        # 降級要落帳，KPI 的 fallback 三桶才分得出「用了備援」與「完全沒來源」
        # （階段 8 `evidence_stats` 釘住的分界，不可合併）。
        state.setdefault("source_degradations", []).append({
            "item": "equipment_dispatch",
            "trigger": "source_down",
            "status": "fallback_used" if where else "no_source_available",
            "from": "GOOGLE_SHEETS",
            "to": fell_back_to,
            "warning": warning,
        })
        state.setdefault("active_errors", []).append({"code": "SHEET-DISPATCH-UNAVAILABLE", "severity": "P3",
            "class_": "A", "triggered_at": now_taipei().isoformat(), "resolved": False,
            "description": warning, "evidence_ids": [], "requires_human_review": True})


def compose_dispatch(data, trace=None):
    from backend.services.report_composer import _pipe_table
    rows, cell_sources = [], []
    for item in data["rows"]:
        # JSON round trips stringify integer keys in saved evidence.
        numbers = {int(k): v for k, v in item["numbers"].items()}
        sources = {int(k): v for k, v in item["sources"].items()}
        # Older snapshots intentionally omitted the newly selected units.
        # They stay missing; never reassign an old column or manufacture zero.
        row = [item["label"]] + ["未提供" if numbers.get(c) is None else str(numbers[c]) for c in MAIN.values()]
        rows.append(row)
        cell_sources.append({i+1: sources.get(c) for i, c in enumerate(MAIN.values())})
    if trace is not None:
        start = len(trace.records)
        trace.record_table(HEADERS, rows, chapter="柒、出動救災人員及裝備情形", table_id="equipment_dispatch_sheet")
        for record in trace.records[start:]:
            record["source"] = cell_sources[record["row_index"]][record["column_index"]]
    lines = ["## 柒、出動救災人員及裝備情形", "（資料來源：Google Sheet 人車裝備通報表；總計保留來源填報值）", ""]
    lines += _pipe_table(HEADERS, rows)
    observation = datetime.fromisoformat(data['observation_time']).strftime('%Y/%m/%d %H:%M')
    fetched = datetime.fromisoformat(data['fetched_at']).strftime('%Y/%m/%d %H:%M')
    lines += ["", f"填報時間：{observation}；採集時間：{fetched}",
              "未提供表示來源空白或該版本未保存此欄，不代表無出動；各救災單位僅列人員及車輛。"]
    conflicts = [d for d in data["conflicts"] if d["field"] in MAIN]
    if conflicts:
        lines.append("注意：" + "、".join(d["field"] for d in conflicts) + "的來源總計與鄉鎮加總不一致，待填報單位確認。")
    return "\n".join(lines) + "\n"
