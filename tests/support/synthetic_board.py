"""合成一份最小可用的看板 TSV 匯出（測試用）。

## 為什麼不直接用開發機的 `backend/data/board_export/`

那份是真實災情資料而且**刻意 gitignore**，CI 上根本不存在；測試若依賴它，
在別人機器上會變成「跳過」或「紅燈」，兩種都不是我們想要的結果。

這裡合成的是 `board_export._TABLES` 的全部 20 張表（多數只有表頭），
足以跑通 `resolve_event → report_cutoffs → build_state → compose_markdown`
這條**真正的產報路徑**——測的是真的產報，不是 stub。
"""
from __future__ import annotations

from pathlib import Path

#: 欄名取自 `board_export` 實際會讀的欄位。多的欄位無害，少的欄位會讓對應的
#: builder 讀到 None——所以這裡寧可多寫幾欄。
HEADERS: dict[str, list[str]] = {
    "eventheader": ["id", "title", "addtime", "begtime"],
    "eventtype": ["id", "name"],
    "unit": ["id", "name"],
    "eventdetail": [
        "id", "eventheader_id", "eventtype_id", "unit_id", "township",
        "content", "indate", "status",
    ],
    "statusheader": ["id", "eventheader_id", "title", "indate"],
    "rain": ["id", "statusheader_id", "sid", "name", "amount", "indate"],
    "wind": ["id", "statusheader_id", "sid", "name", "speed", "indate"],
    "rescue": ["id", "statusheader_id", "unit_id", "person", "car", "indate"],
    "river": ["id", "statusheader_id", "name", "level", "indate"],
    "stoneyellow": ["id", "statusheader_id", "township", "content", "indate"],
    "stonered": ["id", "statusheader_id", "township", "content", "indate"],
    "evacuation": ["id", "statusheader_id", "township", "person", "indate"],
    "shelter": ["id", "statusheader_id", "township", "name", "person", "indate"],
    "casualties": ["id", "statusheader_id", "township", "kind", "person", "indate"],
    "mountcontact": ["id", "statusheader_id", "content", "indate"],
    "fisherman": ["id", "statusheader_id", "content", "indate"],
    "citycenter": ["id", "statusheader_id", "content", "indate"],
    "floodview": ["id", "statusheader_id", "township", "content", "indate"],
    "water": ["id", "statusheader_id", "township", "content", "indate"],
    "electricity": ["id", "statusheader_id", "township", "content", "indate"],
}

EVENT_TITLE = "演練測試颱風災害應變中心"
EVENT_KEYWORD = "演練測試"


def write_export_dir(target: Path, rows: dict | None = None) -> Path:
    """寫出一份合成匯出目錄，回傳該目錄。"""
    target.mkdir(parents=True, exist_ok=True)
    rows = rows or default_rows()
    for name, headers in HEADERS.items():
        lines = ["\t".join(headers)]
        for row in rows.get(name, []):
            lines.append("\t".join(str(row.get(head, "")) for head in headers))
        (target / f"{name}.tsv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target


def default_rows() -> dict:
    """一個事件、兩報。第二報有一筆災情明細，讓報告不是整片空的。"""
    return {
        "eventheader": [
            {
                "id": 1,
                "title": EVENT_TITLE,
                "addtime": "2026-09-01 08:00:00",
                "begtime": "202609010800",
            }
        ],
        "statusheader": [
            {
                "id": 10, "eventheader_id": 1,
                "title": "第一報-08時", "indate": "2026-09-01 08:05:00",
            },
            {
                "id": 11, "eventheader_id": 1,
                "title": "第二報-11時", "indate": "2026-09-01 11:05:00",
            },
        ],
        "eventtype": [{"id": 5, "name": "道路"}],
        "unit": [{"id": 3, "name": "臺東縣政府"}],
        "eventdetail": [
            {
                "id": 100, "eventheader_id": 1, "eventtype_id": 5, "unit_id": 3,
                "township": "臺東市", "content": "中華路積水約10公分",
                "indate": "2026-09-01 09:30:00", "status": "1",
            }
        ],
    }
