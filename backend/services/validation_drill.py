"""人工×AI 平行演練的場次編排（階段 10）。

## 這一層在做什麼、不做什麼

**做**：把一次演練所需要的東西備齊並固定下來——凍結輸入、鎖定資料截止時間、
建立工作目錄、產出人工組要拿的題目本與要填的紀錄表、嚴格解析交回來的紀錄表。

**不做**：比對、判定、產報告。那些是 `parallel_validation` 與 `validation_report`
的事，本模組一律呼叫它們。這裡沒有第二套比對引擎，也沒有第二套模式標籤。

## 為什麼要有這一層

階段 9 的 CLI 可以「建 run → 登錄版本 → 比對 → 產報告」，但那是給**已經有兩份
成品**的情況用的。一次真的有人參與的演練，難的是成品出現之前：

- 人工組與 AI 組的輸入必須**同源且各自留下指紋**，否則差異裡混進「兩邊看到的資料不同」；
- 人工端的開始與完成時間**只能由人填**，系統推估或用檔案 mtime 冒充都是造假；
- 「還沒輪到我」與「我做完了」必須有人看得懂的檢查清單，否則演練會停在沒人知道
  該誰動手的狀態。

## 不可代填，是程式擋的，不是靠自律

`parse_manual_record()` 對缺時間、樣板佔位字串未替換、完成早於開始一律當場失敗，
而且**本模組沒有任何一個分支會產生人工時間的預設值**——沒有 `or iso_now()`，
沒有讀檔案 mtime，沒有「沒填就抓現在」。
"""
from __future__ import annotations

import hashlib
import io
import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import yaml

from backend.services import board_export, report_structure
from backend.services import parallel_validation as pv

ROOT = Path(__file__).resolve().parents[2]

#: 演練工作目錄。**不進版控**：裡面有承辦人姓名與真實災情原文。
#: 進版控的只有去識別化之後的 `docs/evidence/parallel_validation/<run_id>/`。
DEFAULT_WORK_ROOT = ROOT / "data" / "validation_drills"

RUNBOOK_NAME = "runbook.md"
BRIEF_NAME = "題目本.md"
MANUAL_RECORD_NAME = "人工紀錄表.md"
INPUT_DIGEST_NAME = "INPUT_DIGEST.txt"

#: 樣板裡的待填標記。解析時只要值裡還含這個字串，就當成「沒填」而不是「填了這幾個字」。
PLACEHOLDER_MARK = "請填寫"

#: 題目本**不輸出**這些鍵：它們是系統已經寫好的敘述句（摘要段、警戒區文字等）。
#: 把成品句子放進題目本，等於先給人工組看了一半的答案，比對出來的「相同」
#: 就不再是兩邊獨立作業的結果。
_PROSE_KEYS = frozenset(
    {
        "summary_power", "summary_casualty", "summary_river", "summary_shelter",
        "traffic_summary", "warning_zone", "fisher_relocation",
        "case_control_summary",
    }
)

#: 題目本也不輸出這些鍵：內部欄位或體積過大，對人工作業沒有幫助。
#: `raw_evidence` 留在凍結的 state JSON 裡，要查得到，只是不印在題目本上。
_INTERNAL_KEYS = frozenset(
    {"raw_evidence", "run_id", "d_state_vector", "_value_source_registry"}
)


class DrillError(RuntimeError):
    """演練場次本身不成立（找不到報次、輸入缺失、紀錄表不合法）。呼叫端應當場失敗。"""


# ── 目錄 ────────────────────────────────────────────────────────


def drill_dir(validation_run_id: str, *, work_root: Path | str | None = None) -> Path:
    return Path(work_root or DEFAULT_WORK_ROOT) / validation_run_id


def drill_paths(
    validation_run_id: str, *, work_root: Path | str | None = None, report_seq: int = 0
) -> dict:
    base = drill_dir(validation_run_id, work_root=work_root)
    return {
        "base": base,
        "input": base / "input",
        "frozen_tables": base / "input" / "board_export",
        "brief": base / "input" / BRIEF_NAME,
        "input_digest": base / "input" / INPUT_DIGEST_NAME,
        "manual": base / "manual",
        "manual_record": base / "manual" / MANUAL_RECORD_NAME,
        "manual_report": base / "manual" / f"seq_{report_seq:02d}.md",
        "ai": base / "ai",
        "runbook": base / RUNBOOK_NAME,
    }


# ── 凍結輸入 ────────────────────────────────────────────────────


def freeze_tables(src_dir: Path | str, dst_dir: Path | str) -> dict:
    """把看板 TSV 位元複製到演練目錄，並算出可重現的指紋。

    用 `shutil.copy2` 逐檔複製而不是「重新匯出一份」：重新匯出會在演練期間再讀一次
    來源，那時來源可能已經變了，而「兩組的輸入同源」正是這次演練的第一條規則。

    指紋走 `pv.digest_files()`（以**檔名**與內容雜湊合成），所以換一台機器、換一個
    目錄重算仍是同一個值——指紋要能被別人驗，不能綁在本機路徑上。
    """
    src = Path(src_dir)
    dst = Path(dst_dir)
    sources = sorted(src.glob("*.tsv"))
    if not sources:
        raise DrillError(f"{src} 底下沒有任何 .tsv，無法凍結演練輸入。")
    dst.mkdir(parents=True, exist_ok=True)
    frozen: list[Path] = []
    for path in sources:
        target = dst / path.name
        shutil.copy2(path, target)
        frozen.append(target)
    digest = pv.digest_files(frozen)
    return {"files": frozen, "digest": digest, "source_dir": src}


def write_input_digest(path: Path | str, digest: dict, *, source_dir: Path) -> None:
    """指紋清單。格式與 `sha256sum` 相容，讓收到這批資料的人可以自己驗。"""
    lines = [
        "# 演練輸入指紋（SHA-256）",
        f"# 來源目錄：{source_dir}",
        f"# 合成指紋：{digest['digest']}",
        f"# 檔案數：{digest['file_count']}",
        "",
    ]
    for entry in digest["files"]:
        lines.append(f"{entry.get('sha256') or 'ERROR'}  {Path(entry['path']).name}")
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")


def verify_input_digest(path: Path | str, frozen_dir: Path | str) -> list[str]:
    """重算凍結目錄的雜湊，與 `INPUT_DIGEST.txt` 比對。回傳問題清單（空＝相符）。"""
    digest_path = Path(path)
    frozen = Path(frozen_dir)
    if not digest_path.exists():
        return [f"缺少 {digest_path.name}"]
    listed: dict[str, str] = {}
    for line in digest_path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("  ")
        if len(parts) != 2:
            return [f"{digest_path.name} 格式不合法：{line.strip()!r}"]
        listed[parts[1].strip()] = parts[0].strip()
    problems: list[str] = []
    actual = {path.name for path in frozen.glob("*.tsv")}
    missing = sorted(set(listed) - actual)
    extra = sorted(actual - set(listed))
    if missing:
        problems.append("凍結目錄少了：" + "、".join(missing))
    if extra:
        problems.append("凍結目錄多了未列入指紋的檔：" + "、".join(extra))
    for name, expected in listed.items():
        target = frozen / name
        if not target.exists():
            continue
        digest = hashlib.sha256()
        with target.open("rb") as handle:
            for block in iter(lambda: handle.read(1 << 16), b""):
                digest.update(block)
        if digest.hexdigest() != expected:
            problems.append(f"凍結輸入內容與指紋不符：{name}")
    return problems


# ── 資料截止時間 ────────────────────────────────────────────────


def resolve_cutoff(tables: dict, event: str, report_seq: int) -> tuple[str, str]:
    """（事件, 報次）→（官方資料截止時間, 這個時間取自哪裡）。

    取自 `board_export.report_cutoffs()`——**看板自己記的官方 cutoff**，
    不是「現在幾點」也不是檔案時間。找不到該報次時列出有哪幾報，
    當場失敗；隨便挑一報會讓整場演練比錯東西。
    """
    header_id = board_export.resolve_event(tables, event)
    cutoffs = board_export.report_cutoffs(tables, header_id)
    for seq, _statusheader_id, cutoff in cutoffs:
        if seq == report_seq and cutoff:
            return str(cutoff), (
                f"board_export.report_cutoffs（eventheader_id={header_id}，"
                f"第 {report_seq} 報）"
            )
    available = "、".join(str(seq) for seq, _sid, _c in cutoffs) or "（無）"
    raise DrillError(
        f"事件「{event}」查無第 {report_seq} 報的官方資料截止時間；"
        f"可用報次：{available}"
    )


# ── 題目本 ──────────────────────────────────────────────────────


def _md_escape(value: Any) -> str:
    return str("" if value is None else value).replace("|", "\\|").replace("\n", " ")


def _render_rows(rows: list) -> list[str]:
    """一組 dict 列 → Markdown 表格。欄位取所有列的聯集，維持第一次出現的順序。"""
    columns: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        for key in row:
            if key not in columns:
                columns.append(key)
    if not columns:
        return [f"（{len(rows)} 筆非表格資料：{_md_escape(rows)[:200]}）", ""]
    lines = [
        "| " + " | ".join(columns) + " |",
        "|" + "|".join(["---"] * len(columns)) + "|",
    ]
    for row in rows:
        if not isinstance(row, dict):
            continue
        lines.append(
            "| " + " | ".join(_md_escape(row.get(col)) for col in columns) + " |"
        )
    lines.append("")
    return lines


def render_brief(state: dict, *, event: str, report_seq: int, data_cutoff: str,
                 snapshot_digest: str) -> str:
    """人工組拿到的題目本：看板資料的結構化匯出，**不含任何已寫好的敘述句**。

    ⚠ 這件事要寫在題目本第一頁，也要寫進最後的比較報告：兩組的輸入**同源但不同
    呈現**——AI 讀的是完整的凍結看板 TSV，人工組讀的是由同一份 TSV 產生、拿掉
    系統敘述句並轉成表格的題目本。因此：

    - 「相同」的欄位裡有一部分是**資料本身就一樣**，不是「AI 寫得跟人一樣」；
    - 「缺漏」不必然是誰漏寫，也可能是**那一格沒有出現在題目本上**。

    這次演練能回答的是「同源資料下，兩邊整理出來的報告差在哪」，
    **不能**回答「AI 有多會判斷」，也**不得**寫成「兩組使用相同輸入」。
    """
    lines = [
        f"# 演練題目本：{event} 第 {report_seq} 報",
        "",
        "> **這是演練用的題目，不是報告。** 以下是災情看板在鎖定截止時間之前的資料，",
        "> 已依主題整理成表格。請依現行 SOP 完成一份處置報告。",
        "",
        "| 項目 | 內容 |",
        "|---|---|",
        f"| 事件 | {_md_escape(event)} |",
        f"| 報次 | 第 {report_seq} 報 |",
        f"| **資料截止時間** | **{_md_escape(data_cutoff)}** |",
        f"| AI 端輸入指紋 | `{snapshot_digest}` |",
        "",
        "> ⚠ 你手上這一份是**由 AI 端那批看板資料整理出來的題目本**，兩者同源但呈現",
        "> 不同（本份已拿掉系統寫好的敘述句、轉成表格）。比較報告會分別列出兩邊的",
        "> 指紋，並且**不會**宣稱兩組使用「相同輸入」。",
        "",
        "## 作業須知",
        "",
        "1. 只能使用本題目本的資料，以及平時就會用的範本與法規文件。",
        "2. **不得參考系統產出的草稿**（AI 版已封存，演練期間不會提供）。",
        "3. 開始作業前，請先在「人工紀錄表」親手填寫開始時間；完成後親手填寫完成時間。",
        "4. 過程中任何一次「回頭改」「查別的資料」「推翻先前寫法」，都請在紀錄表的",
        "   人工介入欄位記一筆，並寫下原因。",
        "",
        "## 報告應有章節",
        "",
    ]
    lines += [
        f"- {no}、{title}"
        for no, title, _keywords in report_structure.CANONICAL_CHAPTERS
    ]
    lines += ["", "## 看板資料", ""]

    for key in sorted(state):
        if key in _PROSE_KEYS or key in _INTERNAL_KEYS:
            continue
        value = state[key]
        if value in (None, "", [], {}):
            continue
        lines.append(f"### `{key}`")
        lines.append("")
        if isinstance(value, list):
            lines += _render_rows(value)
        elif isinstance(value, dict):
            lines += ["| 欄位 | 值 |", "|---|---|"]
            lines += [
                f"| {_md_escape(k)} | {_md_escape(v)} |" for k, v in value.items()
            ]
            lines.append("")
        else:
            lines += [_md_escape(value), ""]

    lines += [
        "---",
        "",
        "### 本題目本刻意不提供的東西",
        "",
        "- 系統已經寫好的摘要句與警戒區敘述（那是報告的一部分，不是原始資料）。",
        "- 同事件其他報次的報告。",
        "- 系統這一次產出的草稿。",
        "",
    ]
    return "\n".join(lines)


# ── 人工紀錄表 ──────────────────────────────────────────────────


def render_manual_record_template(
    *, validation_run_id: str, event: str, report_seq: int, data_cutoff: str
) -> str:
    """空白人工紀錄表。上半是機器要讀的欄位，下半是給人看的填寫說明。

    刻意用 YAML front-matter 而不是純表格：表格好看但解析脆弱，而這份表單裡的
    時間欄位是**唯一**能證明人工端耗時的東西，解析失敗必須是明確的錯誤，
    不能是「讀成空字串然後當作沒填」。
    """
    front = {
        "validation_run_id": validation_run_id,
        "event": event,
        "report_seq": report_seq,
        "data_cutoff": data_cutoff,
        "author": f"（{PLACEHOLDER_MARK}：作業人員姓名或代號）",
        "started_at": f"（{PLACEHOLDER_MARK}：2026-09-02T09:00:00+08:00）",
        "completed_at": f"（{PLACEHOLDER_MARK}：2026-09-02T11:30:00+08:00）",
        "interventions": [],
        "references": [],
        "notes": "",
    }
    body = f"""---
{yaml.safe_dump(front, allow_unicode=True, sort_keys=False).strip()}
---

# 人工作業紀錄表：{event} 第 {report_seq} 報

## 怎麼填

- `author`：實際作業的人。要記代號也可以，但整場演練要一致。
- `started_at` / `completed_at`：**請在動手當下與完成當下親自填**，
  格式 `YYYY-MM-DDTHH:MM:SS+08:00`（要帶 `+08:00`）。
  系統**不會**幫你推估這兩個時間；沒填就登錄不進去，演練也就不成立。
- `interventions`：每一次「回頭改」「改查別的資料」「推翻先前寫法」記一筆：

  ```yaml
  interventions:
    - type: correction        # correction / source_fix / override / annotation / rerun
      reason: 陸章道路封閉筆數與看板對不上，回頭重數
      target: 陸、災情統計
      occurred_at: 2026-09-02T10:12:00+08:00   # 可省略
  ```

- `references`：作業時參考了哪些東西（範本、法規、往例報告）。
  **不得列入系統這一次產出的草稿**。
- `notes`：其他想說的（例如哪一段特別花時間、哪些資料看不懂）。

## 交回方式

1. 這份表填好，存回原位置。
2. 報告本身存成 `../manual/seq_{report_seq:02d}.md`（Markdown）。
3. 通知承辦這場演練的人執行登錄；在登錄之前，這兩個檔都還可以改。

## 簽名

- 作業人員：＿＿＿＿＿＿＿＿＿＿
- 日期：＿＿＿＿＿＿＿＿＿＿
"""
    return body


def _require_filled(value: Any, field: str) -> str:
    text = "" if value is None else str(value).strip()
    if not text:
        raise DrillError(f"人工紀錄表的 `{field}` 沒有填寫。這一欄不得由系統代填。")
    if PLACEHOLDER_MARK in text:
        raise DrillError(
            f"人工紀錄表的 `{field}` 還是樣板文字（{text!r}），請由實際作業的人填寫。"
        )
    return text


def _parse_time(value: str, field: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("/", "-"))
    except ValueError as exc:
        raise DrillError(
            f"人工紀錄表的 `{field}` 不是合法時間：{value!r}"
            "（範例：2026-09-02T09:00:00+08:00）"
        ) from exc
    if parsed.tzinfo is None:
        raise DrillError(
            f"人工紀錄表的 `{field}` 缺少時區：{value!r}。"
            "請寫成 2026-09-02T09:00:00+08:00——沒有時區的時間跟系統端的時間無法相減。"
        )
    return parsed


def _intervention_time(value: str, index: int, started, completed) -> str:
    """人工介入的時間必須落在作業區間內。

    區間外的介入時間不是筆誤就是別場的紀錄。它會出現在對外的人工介入表上，
    而讀的人會理解成「這個人在那個時刻正在做這份報告」。
    """
    parsed = _parse_time(value, f"interventions[{index}].occurred_at")
    if not (started <= parsed <= completed):
        raise DrillError(
            f"第 {index} 筆人工介入的時間 {value} 不在作業區間內"
            f"（{started.isoformat()} ~ {completed.isoformat()}）。"
        )
    return parsed.isoformat()


def parse_manual_record(text: str) -> dict:
    """人工紀錄表 → 結構化資料。**缺一不可，一律當場失敗。**

    這個函式是「人工時間不得由系統推估或補填」這條規則的實作位置：
    它沒有任何預設值分支，也不看檔案時間。缺什麼就說缺什麼，讓人回去補。
    """
    if not text or "---" not in text:
        raise DrillError("人工紀錄表缺少 YAML front-matter（開頭與結尾的 `---`）。")
    parts = text.split("---")
    if len(parts) < 3:
        raise DrillError("人工紀錄表的 YAML front-matter 不完整。")
    try:
        front = yaml.safe_load(parts[1])
    except yaml.YAMLError as exc:
        raise DrillError(f"人工紀錄表的 YAML 解析失敗：{exc}") from exc
    if not isinstance(front, dict):
        raise DrillError("人工紀錄表的 front-matter 不是一組欄位。")

    # **場次欄位全部必填**（階段 10 外部程式審查 H-03）。
    # 原本只有 `validation_run_id` 有填才比，`event`／`report_seq` 從頭到尾沒比過：
    # 把別場的紀錄表刪掉編號那一行，整份人工作業就能掛到這一場來。
    # 沉默不能算作相符——這與 `_assert_belongs_to_run` 對版本的要求是同一條原則。
    validation_run_id = _require_filled(
        front.get("validation_run_id"), "validation_run_id"
    )
    event = _require_filled(front.get("event"), "event")
    report_seq_raw = _require_filled(front.get("report_seq"), "report_seq")
    try:
        report_seq = int(str(report_seq_raw).strip())
    except ValueError as exc:
        raise DrillError(
            f"人工紀錄表的 `report_seq` 不是數字：{report_seq_raw!r}"
        ) from exc
    data_cutoff = str(front.get("data_cutoff") or "").strip()

    author = _require_filled(front.get("author"), "author")
    started_raw = _require_filled(front.get("started_at"), "started_at")
    completed_raw = _require_filled(front.get("completed_at"), "completed_at")
    started = _parse_time(started_raw, "started_at")
    completed = _parse_time(completed_raw, "completed_at")
    if completed <= started:
        # 相等也要擋：一份八章處置報告不可能 0 秒完成，而「人工耗時 0 ms」
        # 印在報告上看起來跟真的一樣（H-03 實測就是這樣過關的）。
        raise DrillError(
            f"完成時間（{completed_raw}）沒有晚於開始時間（{started_raw}）。"
            "系統不會自作主張幫你對調，也不接受 0 秒完成一份報告。"
        )

    interventions: list[dict] = []
    raw_interventions = front.get("interventions") or []
    if not isinstance(raw_interventions, list):
        raise DrillError("`interventions` 必須是一個清單（可以是空清單 `[]`）。")
    for index, item in enumerate(raw_interventions, start=1):
        if not isinstance(item, dict):
            raise DrillError(f"第 {index} 筆人工介入不是一組欄位：{item!r}")
        kind = str(item.get("type") or "").strip()
        if kind not in pv.INTERVENTION_TYPES:
            raise DrillError(
                f"第 {index} 筆人工介入的 type={kind!r} 不合法；"
                f"可用：{'、'.join(pv.INTERVENTION_TYPES)}"
            )
        reason = str(item.get("reason") or "").strip()
        if not reason or PLACEHOLDER_MARK in reason:
            raise DrillError(
                f"第 {index} 筆人工介入沒有寫原因。"
                "「改了什麼」沒有「為什麼改」就不是稽核紀錄。"
            )
        interventions.append(
            {
                "intervention_type": kind,
                "reason": reason,
                "actor": str(item.get("actor") or author).strip(),
                "target": (str(item["target"]).strip() if item.get("target") else None),
                "detail": (str(item["detail"]).strip() if item.get("detail") else None),
                "occurred_at": (
                    _intervention_time(
                        str(item["occurred_at"]).strip(), index, started, completed
                    )
                    if item.get("occurred_at")
                    else None
                ),
            }
        )

    references = front.get("references") or []
    if not isinstance(references, list):
        raise DrillError("`references` 必須是一個清單（可以是空清單 `[]`）。")

    return {
        "validation_run_id": validation_run_id,
        "event": event,
        "report_seq": report_seq,
        "data_cutoff": data_cutoff or None,
        "author": author,
        "started_at": started.isoformat(),
        "completed_at": completed.isoformat(),
        "duration_seconds": int((completed - started).total_seconds()),
        "interventions": interventions,
        "references": [str(item) for item in references],
        "notes": str(front.get("notes") or "").strip(),
    }


# ── 演練操作清單 ────────────────────────────────────────────────


def render_runbook(
    *, validation_run_id: str, mode: str, event: str, report_seq: int,
    data_cutoff: str, cutoff_source: str, snapshot_digest: str, paths: dict,
    manual_brief_digest: str = "（尚未產生）",
) -> str:
    mode_label = pv.mode_label(mode)
    rel = {name: _rel_to_root(path) for name, path in paths.items()}
    return f"""# 演練操作清單：{validation_run_id}

> **驗證模式：{mode_label}（`{mode}`）**
> {pv.MODE_DISCLAIMERS[mode]}

## 一、這場演練的固定前提

| 項目 | 內容 |
|---|---|
| 驗證編號 | `{validation_run_id}` |
| 事件 | {event} |
| 報次 | 第 {report_seq} 報 |
| **資料截止時間（鎖定）** | **{data_cutoff}** |
| 截止時間取自 | {cutoff_source} |
| AI 端輸入指紋 | `{snapshot_digest}` |
| 人工端題目本指紋 | `{manual_brief_digest}` |

資料截止時間鎖定後**不能改**。要換一個截止時間，只能另開一場演練——
中途換前提，差異裡就會混進「兩邊看到的資料本來就不同」。

## 二、角色

| 角色 | 負責 |
|---|---|
| 人工組 | 依現行 SOP 獨立完成報告，親自填寫開始／完成時間與人工介入紀錄 |
| 演練承辦 | 執行 `drill-ai`／`drill-manual`／`drill-finalize`，不介入人工組作業 |
| 核可者 | 看完比較報告後記錄最終核可結果 |

## 三、時序（照順序做，不要跳）

1. **（已完成）備場**：凍結輸入、鎖定截止時間、產出題目本與紀錄表。
2. **（已完成或即將完成）AI 版先跑並封存**
   `python backend/scripts/validation_run.py drill-ai --run {validation_run_id}`
   走的是正式的看板 DB 回溯產報路徑，輸入釘死在凍結副本。
   產物封存在 `{rel['ai']}`，**演練期間不得提供給人工組**。
3. **發題**：把 `{rel['brief']}` 與 `{rel['manual_record']}` 交給人工組。
4. **人工作業**：人工組動手前先填 `started_at`，完成後填 `completed_at`，
   報告存成 `{rel['manual_report']}`。
5. **登錄人工版**
   `python backend/scripts/validation_run.py drill-manual --run {validation_run_id}`
6. **比對與產報告**
   `python backend/scripts/validation_run.py drill-finalize --run {validation_run_id}`
7. **記錄最終核可**
   `python backend/scripts/validation_run.py decide --run {validation_run_id} --decision … --decided-by … --reason …`

任何時候想知道「現在該誰動手」：
`python backend/scripts/validation_run.py drill-status --run {validation_run_id}`

## 四、禁則

- 人工組**不得**參考系統產出的草稿，也不得參考同事件其他報次的既有報告。
- 人工端的開始／完成時間**只能由人填**。系統不會推估，也不接受用檔案時間代替。
- AI 版必須是正式產報路徑真正產出的那一份，不得另外跑一支腳本產一份「長得很像」的。
- 演練結果**只能標示為「{mode_label}」**，不得寫成其他模式。

## 五、這場演練不會回答的事

- **不會**回答「AI 寫得比人好還是差」。工具只出四類判定（相同／不同／缺漏／
  額外生成），不出相同率、不出品質分數。孰優孰劣是人的判斷。
- 兩組的輸入**同源但不同呈現**（AI 讀完整凍結 TSV，人工組讀由同一份 TSV 產生的
  題目本）。所以「相同」的欄位裡有一部分是資料本身就一樣，而「缺漏」也可能是
  那一格沒出現在題目本上。**不得**寫成「兩組使用相同輸入」。
- 本次 AI 側走的是看板 DB 回溯產報路徑，**這條路不含 A3／Format Gate／A5／
  Agent B／階段 5 數值檢核**。因此「固定規則攔截」「AI 品質提示」在紀錄上會標
  `not_applicable`（不適用），那不是「跑了但沒攔到」。
"""


def _rel_to_root(path: Path) -> str:
    try:
        return Path(path).resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return Path(path).as_posix()


# ── 備場 ────────────────────────────────────────────────────────


def prepare_drill(
    *,
    validation_run_id: str,
    mode: str,
    event: str,
    report_seq: int,
    export_dir: Path | str = board_export.DEFAULT_EXPORT_DIR,
    work_root: Path | str | None = None,
    notes: Optional[str] = None,
    db_path: str | Path | None = None,
) -> dict:
    """備一場演練：凍結輸入 → 鎖定截止時間 → 建 run → 產出三份表單。

    **不產生任何報告，也不登錄任何版本。** 備場階段就產出成品，等於在人工組動手
    之前先有了答案。
    """
    if mode not in pv.PARALLEL_MODES:
        raise DrillError(
            f"演練場次的模式只能是 {'、'.join(pv.PARALLEL_MODES)}，收到 {mode!r}。"
            "缺人工版的重跑請用 historical-replay。"
        )

    paths = drill_paths(validation_run_id, work_root=work_root, report_seq=report_seq)
    for key in ("base", "input", "manual", "ai"):
        paths[key].mkdir(parents=True, exist_ok=True)

    frozen = freeze_tables(export_dir, paths["frozen_tables"])
    write_input_digest(
        paths["input_digest"], frozen["digest"], source_dir=frozen["source_dir"]
    )

    tables = board_export.load_tables(paths["frozen_tables"])
    data_cutoff, cutoff_source = resolve_cutoff(tables, event, report_seq)
    state = board_export.build_state(tables, event, report_seq)

    # 重跑備場時，輸入指紋必須與這場演練當初鎖定的相同。
    # `create_run()` 對已存在的 run 只比 `data_cutoff` 就直接回傳（冪等），
    # 於是「來源 TSV 在演練期間被更新過」會靜靜地留下一個新的 INPUT_DIGEST.txt，
    # 而帳本裡還是舊指紋——兩組拿到的其實不是同一批輸入，報告卻照樣宣稱是。
    existing = pv.get_run(validation_run_id, db_path=db_path)
    if existing and existing.get("snapshot_digest") not in (
        None, "", frozen["digest"]["digest"],
    ):
        raise DrillError(
            f"{validation_run_id} 當初鎖定的輸入指紋是 "
            f"{existing['snapshot_digest']}，重新凍結後算出來是 "
            f"{frozen['digest']['digest']}——來源資料已經變了。"
            "要用新的輸入，請另開一場演練。"
        )

    # 題目本要先寫出來，才算得出**人工端拿到的那一份**的指紋。
    #
    # 兩邊的輸入是「同源、不同呈現」：AI 讀完整的凍結 TSV，人工組讀由同一份 TSV
    # 產生的題目本（拿掉系統已寫好的敘述句、轉成表格）。這不是位元相同，
    # 所以**兩邊各自留一個指紋**，比較報告才有辦法說清楚人工那邊實際看到了什麼。
    # （階段 10 外部程式審查 H-02：原本只有一個指紋，而文件宣稱「同一份輸入」。）
    paths["brief"].write_text(
        render_brief(
            state,
            event=event,
            report_seq=report_seq,
            data_cutoff=data_cutoff,
            snapshot_digest=frozen["digest"]["digest"],
        ),
        encoding="utf-8",
    )
    brief_digest = pv.digest_files([paths["brief"]])
    input_manifest = [
        {**entry, "role": "ai_input"} for entry in frozen["digest"]["files"]
    ] + [
        {**entry, "role": "manual_brief"} for entry in brief_digest["files"]
    ]

    pv.create_run(
        validation_run_id,
        mode=mode,
        event_key=event,
        report_seq=report_seq,
        data_cutoff=data_cutoff,
        cutoff_source=cutoff_source,
        # run 層的 snapshot_digest 仍是 AI 端輸入的指紋——`_assert_belongs_to_run`
        # 拿它跟產報流程宣告的值核對。人工端那一份放在 snapshot_ref 裡，
        # 以 `role` 區分，兩邊都查得到。
        snapshot_digest=frozen["digest"]["digest"],
        snapshot_ref=json.dumps(input_manifest, ensure_ascii=False),
        notes=notes,
        db_path=db_path,
    )
    # 紀錄表**不覆蓋**：重跑備場不該把人工組已經填的時間洗掉。
    if not paths["manual_record"].exists():
        paths["manual_record"].write_text(
            render_manual_record_template(
                validation_run_id=validation_run_id,
                event=event,
                report_seq=report_seq,
                data_cutoff=data_cutoff,
            ),
            encoding="utf-8",
        )
    paths["runbook"].write_text(
        render_runbook(
            validation_run_id=validation_run_id,
            mode=mode,
            event=event,
            report_seq=report_seq,
            data_cutoff=data_cutoff,
            cutoff_source=cutoff_source,
            snapshot_digest=frozen["digest"]["digest"],
            manual_brief_digest=brief_digest["digest"],
            paths=paths,
        ),
        encoding="utf-8",
    )

    return {
        "validation_run_id": validation_run_id,
        "mode": mode,
        "mode_label": pv.mode_label(mode),
        "event": event,
        "report_seq": report_seq,
        "data_cutoff": data_cutoff,
        "cutoff_source": cutoff_source,
        "snapshot_digest": frozen["digest"]["digest"],
        "manual_brief_digest": brief_digest["digest"],
        "frozen_file_count": frozen["digest"]["file_count"],
        "paths": {name: _rel_to_root(path) for name, path in paths.items()},
    }


# ── 狀態與下一個動作 ────────────────────────────────────────────

#: 演練的六個步驟。`actor` 是「誰要動手」——這正是停下來時要回報的東西。
DRILL_STEPS = (
    ("prepared", "備場（凍結輸入、鎖定截止時間、產出表單）", "演練承辦"),
    ("ai_registered", "AI 版產出並封存", "演練承辦"),
    ("manual_registered", "人工組完成並登錄人工版", "人工組"),
    ("compared", "逐欄比對", "演練承辦"),
    ("reported", "產出比較報告", "演練承辦"),
    ("decided", "記錄最終核可結果", "核可者"),
)


def drill_status(
    validation_run_id: str,
    *,
    work_root: Path | str | None = None,
    out_root: Path | str | None = None,
    db_path: str | Path | None = None,
) -> dict:
    """這場演練走到哪了，以及**下一個動作是誰要做什麼**。"""
    from backend.services import validation_report

    run = pv.get_run(validation_run_id, db_path=db_path)
    if run is None:
        raise DrillError(f"查無演練 {validation_run_id}；請先跑 drill-prepare。")

    report_seq = int(run.get("report_seq") or 0)
    paths = drill_paths(validation_run_id, work_root=work_root, report_seq=report_seq)
    versions = pv.list_versions(validation_run_id, db_path=db_path)
    comparisons = pv.list_comparisons(validation_run_id, db_path=db_path)
    present = {
        version["side"]
        for version in versions
        if version.get("presence") == pv.PRESENCE_PRESENT
    }
    out_dir = Path(
        out_root or validation_report.DEFAULT_OUT_ROOT
    ) / validation_run_id

    done = {
        "prepared": paths["brief"].exists() and paths["manual_record"].exists(),
        "ai_registered": pv.SIDE_AI in present,
        "manual_registered": pv.SIDE_MANUAL in present,
        "compared": any(
            comparison.get("pair_kind") == "manual_vs_ai"
            and comparison.get("comparable")
            for comparison in comparisons
        ),
        "reported": (out_dir / validation_report.MANIFEST_NAME).exists(),
        "decided": bool(run.get("final_decision"))
        and run.get("final_decision") != "not_submitted",
    }

    steps = [
        {"key": key, "title": title, "actor": actor, "done": bool(done.get(key))}
        for key, title, actor in DRILL_STEPS
    ]
    pending = next((step for step in steps if not step["done"]), None)
    input_problems = verify_input_digest(
        paths["input_digest"], paths["frozen_tables"]
    )

    if pending is None:
        next_action = "演練已完成六個步驟。"
    elif pending["key"] == "manual_registered":
        next_action = (
            "**等待人工組**：請人工組依 "
            f"`{_rel_to_root(paths['brief'])}` 獨立完成第 {report_seq} 報，"
            f"報告存成 `{_rel_to_root(paths['manual_report'])}`，"
            f"並在 `{_rel_to_root(paths['manual_record'])}` 親自填寫開始與完成時間。"
            "人工版交回之前，任何一步都不得代為執行。"
        )
    else:
        next_action = f"下一步由「{pending['actor']}」執行：{pending['title']}。"

    return {
        "validation_run_id": validation_run_id,
        "mode": run.get("mode"),
        "mode_label": pv.mode_label(run["mode"]),
        "event": run.get("event_key"),
        "report_seq": report_seq,
        "data_cutoff": run.get("data_cutoff"),
        "snapshot_digest": run.get("snapshot_digest"),
        "steps": steps,
        "next_step": pending["key"] if pending else None,
        "next_actor": pending["actor"] if pending else None,
        "next_action": next_action,
        "input_integrity": (
            {"status": "ok"}
            if not input_problems
            else {"status": "broken", "problems": input_problems}
        ),
        "work_dir": _rel_to_root(paths["base"]),
    }


def render_status_text(status: dict) -> str:
    lines = [
        f"演練 {status['validation_run_id']}"
        f"（{status['mode_label']}／{status['event']} 第 {status['report_seq']} 報）",
        f"  資料截止時間：{status['data_cutoff']}",
        f"  輸入指紋：{status['snapshot_digest']}",
        f"  凍結輸入完整性：{status['input_integrity']['status']}",
    ]
    for problem in status["input_integrity"].get("problems") or []:
        lines.append(f"    ! {problem}")
    lines.append("  步驟：")
    for step in status["steps"]:
        lines.append(
            f"    [{'x' if step['done'] else ' '}] {step['title']}（{step['actor']}）"
        )
    lines += ["", f"下一個動作：{status['next_action']}"]
    return "\n".join(lines)


def load_manual_record(path: Path | str) -> dict:
    """讀人工紀錄表並解析。順便算原文雜湊——版本落帳時要一起存。

    存雜湊的用意不是防竄改（紀錄表本來就在承辦手上），是讓「這個人工耗時是從
    哪一張表來的」查得回去。沒有它，帳本上的時間就是一個沒有出處的數字。
    """
    raw = io.open(path, encoding="utf-8").read()
    record = parse_manual_record(raw)
    record["record_sha256"] = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    record["record_path"] = Path(path).as_posix()
    return record
