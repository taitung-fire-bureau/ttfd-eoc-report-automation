# -*- coding: utf-8 -*-
"""EMIC 開放資料備份工具。

中央災害應變中心的 EMIC 開放資料只在「開設期間＋結束後 7 天」提供，
本腳本把 data.gov.tw 兩個資料集的原始檔一次抓下來存檔：

- 12851 災情案件資料（XML + CSV x2）
- 77343 災情通用通報表 K1（JSON）

用法（專案根目錄執行）::

    python backend/scripts/emic_opendata_backup.py [--label bawei]

每次執行都會開一個新的時間戳資料夾 ``data/emic_opendata/<YYYYMMDD_HHMMSS>_<label>/``，
內含原始檔、``fetch_metadata.json``（URL/時間/SHA-256/筆數）與人可讀的 ``README.md``。
任一檔失敗不影響其他檔，最後統一回報成功/失敗清單。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import ssl
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from backend.utils.public_errors import public_error, public_reason

PROJECT_ROOT = Path(__file__).resolve().parents[2]
OUTPUT_BASE = PROJECT_ROOT / "data" / "emic_opendata"

TAIPEI_TZ = timezone(timedelta(hours=8))

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)

# 正式網址寫在這裡；`EMIC_OPENDATA_BASE` 只在**明確設值**時覆寫（給失敗情境 E2E
# 指向本機假上游用）。未設或設成空字串一律走正式網址——絕不能因為少設一個變數
# 就靜靜地不去打真的來源。
EMIC_OPENDATA_BASE = (
    (os.getenv("EMIC_OPENDATA_BASE") or "").strip().rstrip("/")
    or "https://portal2.emic.gov.tw/Pub"
)

TARGETS = [
    {
        "dataset": "12851 災情案件資料",
        "filename": "Disaster.xml",
        "url": f"{EMIC_OPENDATA_BASE}/DIM2/OpenData/Disaster.xml",
        "kind": "xml",
    },
    {
        # disaster_cases_1.csv 只是目錄檔，真正完整的案件 CSV 在這裡（每 20 分鐘更新）
        "dataset": "12851 災情案件資料",
        "filename": "Disaster.csv",
        "url": f"{EMIC_OPENDATA_BASE}/DIM2/OpenData/Disaster.csv",
        "kind": "csv",
    },
    {
        "dataset": "12851 災情案件資料",
        "filename": "disaster_cases_1.csv",
        "url": (
            "https://opdadm.moi.gov.tw/api/v1/no-auth/resource/api/dataset/"
            "066CCEC3-24ED-4E1C-AFC7-A60B80AD0CE5/resource/"
            "91293170-D03F-47C9-9EB9-035445EEA60C/download"
        ),
        "kind": "csv",
    },
    {
        "dataset": "12851 災情案件資料",
        "filename": "disaster_cases_2.csv",
        "url": (
            "https://opdadm.moi.gov.tw/api/v1/no-auth/resource/api/dataset/"
            "066CCEC3-24ED-4E1C-AFC7-A60B80AD0CE5/resource/"
            "28A56E22-1E0B-4768-B7B3-2F50134E346A/download"
        ),
        "kind": "csv",
    },
]

# 中央應變中心各部會通報表家族（2026-07-14 探測存活清單；含 77343 K1、77861 A3 出動人車）
# A1傷亡房屋火災/A2危險區勸導/A3出動人車裝備/A4民政/A5房屋損壞/B1環保/C1C2農損/
# D1D2衛福/E1~E5經濟部水電氣/F1F2/G1/H1空勤/J1/K1通用
ERA2_CODES = [
    "A1", "A2", "A3", "A4", "A5", "B1", "C1", "C2", "D1", "D2",
    "E1", "E2", "E3", "E4", "E5", "F1", "F2", "G1", "H1", "J1", "K1",
]
TARGETS += [
    {
        "dataset": f"EMIC 部會通報表 ERA2_{code}",
        "filename": f"ERA2_{code}.json",
        "url": f"{EMIC_OPENDATA_BASE}/ERA2/OpenData/ERA2_{code}.json",
        "kind": "json",
    }
    for code in ERA2_CODES
]


def _build_ssl_contexts():
    """回傳 (名稱, SSLContext) 清單，依序嘗試：系統驗證 → truststore → 不驗證。"""
    contexts = [("default", ssl.create_default_context())]
    try:
        import truststore  # type: ignore

        contexts.append(
            ("truststore", truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
        )
    except ImportError:
        pass
    unverified = ssl.create_default_context()
    unverified.check_hostname = False
    unverified.verify_mode = ssl.CERT_NONE
    contexts.append(("unverified", unverified))
    return contexts


def fetch(url: str, timeout: int = 60):
    """下載 URL，回傳 (bytes, http_status, ssl_mode)。SSL 驗證失敗才逐級降級。"""
    last_error = None
    for name, context in _build_ssl_contexts():
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(
                request, timeout=timeout, context=context
            ) as response:
                return response.read(), response.status, name
        except urllib.error.URLError as exc:
            last_error = exc
            reason = getattr(exc, "reason", None)
            if not isinstance(reason, ssl.SSLError):
                raise
    raise last_error


def summarize_xml(data: bytes) -> dict:
    text = data.decode("utf-8", errors="replace")
    summary = {"contains_bawei": "巴威" in text}
    try:
        root = ET.fromstring(text)
        summary["event_names"] = sorted(
            {
                el.text.strip()
                for el in root.iter()
                if el.text and "應變中心" in el.text and len(el.text.strip()) <= 30
            }
        )
        tag_counts = Counter(el.tag.split("}")[-1] for el in root.iter())
        record_tag, record_count = max(tag_counts.items(), key=lambda kv: kv[1])
        summary["record_tag_guess"] = record_tag
        summary["record_count_guess"] = record_count
        summary["top_tags"] = dict(tag_counts.most_common(8))
    except ET.ParseError as exc:
        summary["parse_error"] = public_reason(exc)
    return summary


def summarize_csv(data: bytes) -> dict:
    text = None
    encoding_used = None
    for encoding in ("utf-8-sig", "cp950"):
        try:
            text = data.decode(encoding)
            encoding_used = encoding
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = data.decode("utf-8", errors="replace")
        encoding_used = "utf-8(replace)"
    rows = list(csv.reader(io.StringIO(text)))
    summary = {
        "encoding": encoding_used,
        "total_rows": len(rows),
        "data_rows": max(len(rows) - 1, 0),
        "contains_bawei": "巴威" in text,
    }
    if rows:
        summary["header"] = rows[0][:25]
    return summary


def _max_list_length(node, path="$"):
    """遞迴找出 JSON 中最長的 list，回傳 (長度, 路徑)。"""
    best = (0, None)
    if isinstance(node, list):
        best = (len(node), path)
        for i, item in enumerate(node[:50]):
            candidate = _max_list_length(item, f"{path}[{i}]")
            if candidate[0] > best[0]:
                best = candidate
    elif isinstance(node, dict):
        for key, value in node.items():
            candidate = _max_list_length(value, f"{path}.{key}")
            if candidate[0] > best[0]:
                best = candidate
    return best


def summarize_json(data: bytes) -> dict:
    text = data.decode("utf-8-sig", errors="replace")
    summary = {"contains_bawei": "巴威" in text}
    try:
        parsed = json.loads(text)
        length, path = _max_list_length(parsed)
        summary["largest_list_length"] = length
        summary["largest_list_path"] = path
        if isinstance(parsed, dict):
            summary["top_keys"] = list(parsed.keys())[:10]
    except json.JSONDecodeError as exc:
        summary["parse_error"] = public_reason(exc)
    return summary


SUMMARIZERS = {"xml": summarize_xml, "csv": summarize_csv, "json": summarize_json}


def run_backup(label: str) -> int:
    started_at = datetime.now(TAIPEI_TZ)
    snapshot_dir = OUTPUT_BASE / f"{started_at.strftime('%Y%m%d_%H%M%S')}_{label}"
    snapshot_dir.mkdir(parents=True, exist_ok=True)

    results = []
    for target in TARGETS:
        record = {
            "dataset": target["dataset"],
            "filename": target["filename"],
            "url": target["url"],
            "fetched_at": datetime.now(TAIPEI_TZ).isoformat(),
        }
        try:
            data, status, ssl_mode = fetch(target["url"])
            (snapshot_dir / target["filename"]).write_bytes(data)
            record.update(
                {
                    "ok": True,
                    "http_status": status,
                    "ssl_mode": ssl_mode,
                    "bytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "summary": SUMMARIZERS[target["kind"]](data),
                }
            )
            if ssl_mode == "unverified":
                print(
                    f"  ⚠ {target['filename']}: SSL 驗證失敗，已降級為不驗證下載",
                    file=sys.stderr,
                )
        except Exception as exc:  # 單檔失敗不中斷其他檔
            record.update({"ok": False, **public_error(exc)})
        results.append(record)
        state = "✅" if record["ok"] else "❌"
        print(f"{state} {target['filename']} <- {target['url']}")
        if record["ok"]:
            print(f"   {record['bytes']:,} bytes, summary={record['summary']}")
        else:
            print(f"   {record['error']}")

    metadata = {
        "label": label,
        "started_at": started_at.isoformat(),
        "snapshot_dir": str(snapshot_dir),
        "results": results,
    }
    (snapshot_dir / "fetch_metadata.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (snapshot_dir / "README.md").write_text(
        _render_readme(metadata), encoding="utf-8"
    )

    failed = [r["filename"] for r in results if not r["ok"]]
    print()
    print(f"快照資料夾：{snapshot_dir}")
    if failed:
        print(f"失敗清單：{failed}")
        return 1
    print(f"{len(results)} 檔全部成功。")
    return 0


def _render_readme(metadata: dict) -> str:
    lines = [
        "# EMIC 開放資料快照",
        "",
        f"- 抓取時間（台北）：{metadata['started_at']}",
        "- 背景：中央災害應變中心結束後 7 天內資料即下架，本快照為離線備份。",
        "- 來源：data.gov.tw 資料集 12851（災情案件資料）、77343（災情通用通報表）。",
        "",
        "| 檔案 | 來源 URL | 狀態 | bytes | SHA-256 |",
        "|---|---|---|---|---|",
    ]
    for r in metadata["results"]:
        if r["ok"]:
            lines.append(
                f"| {r['filename']} | {r['url']} | ✅ | {r['bytes']:,} "
                f"| `{r['sha256'][:16]}…` |"
            )
        else:
            lines.append(f"| {r['filename']} | {r['url']} | ❌ {r['error']} | - | - |")
    lines += ["", "完整細節見同資料夾 `fetch_metadata.json`。", ""]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="備份 EMIC 開放資料")
    parser.add_argument(
        "--label",
        default="bawei",
        help="快照資料夾後綴（預設 bawei，對應巴威颱風）",
    )
    args = parser.parse_args()
    return run_backup(args.label)


if __name__ == "__main__":
    sys.exit(main())
