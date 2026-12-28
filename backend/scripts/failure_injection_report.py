"""把失敗注入測試的結論算成結果報告（階段 7）。

## 為什麼報告要用程式產

`docs/backtest/` 既有三份報告都是人工撰寫的。人工報告的問題不是懶，是**會過期**：
程式改了、測試改了，報告上的數字不會自己跟著動，於是文件開始說一些系統早就
不做的事。對外簡報引用這些數字時，沒有人能當場證明它現在還成立。

這支腳本只做一件事：讀 `tests/failure_injection/_artifacts/results.jsonl`
（由測試在**全部通過時**才寫出），把它排版成 Markdown。報告裡的每一格都對應一次
實際執行過的斷言，重跑測試就會重新產生。

## 用法

    HF_HUB_OFFLINE=1 pytest tests/failure_injection -q     # 先跑出結論
    python backend/scripts/failure_injection_report.py      # 產出報告
    python backend/scripts/failure_injection_report.py --check   # CI 用：有缺格就非 0

`--check` 的存在是為了讓「有情境沒有結論」變成 CI 紅燈，而不是報告上一個安靜的空白。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.failure_injection._scenarios import (  # noqa: E402
    CHECKPOINT_LABELS,
    CHECKPOINTS,
    SCENARIOS,
)

RESULTS_PATH = ROOT / "tests" / "failure_injection" / "_artifacts" / "results.jsonl"
DEFAULT_OUTPUT = ROOT / "docs" / "backtest" / "20260901_failure_injection_report.md"

_STATUS_MARK = {"pass": "✅", "delegated": "🔗", "gap": "⚠", "na": "—"}


def load_results(path: Path) -> dict[tuple[str, str], dict]:
    if not path.exists():
        raise SystemExit(
            f"找不到 {path}\n"
            "請先執行：HF_HUB_OFFLINE=1 pytest tests/failure_injection -q"
        )
    table: dict[tuple[str, str], dict] = {}
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            table[(row["scenario_id"], row["checkpoint"])] = row
    return table


def find_gaps(table: dict[tuple[str, str], dict]) -> list[str]:
    """列出「該有結論卻沒有」的格子。空白與通過必須分得出來。"""
    gaps = []
    for scenario in SCENARIOS:
        for checkpoint in CHECKPOINTS:
            if (scenario.id, checkpoint) not in table:
                gaps.append(f"{scenario.id}／{CHECKPOINT_LABELS[checkpoint]}")
    return gaps


def render(table: dict[tuple[str, str], dict]) -> str:
    total = len(SCENARIOS) * len(CHECKPOINTS)
    passed = sum(1 for row in table.values() if row["status"] == "pass")
    delegated = sum(1 for row in table.values() if row["status"] == "delegated")
    gaps_found = [row for row in table.values() if row["status"] == "gap"]
    na = sum(1 for row in table.values() if row["status"] == "na")

    lines: list[str] = []
    add = lines.append

    add("# 失敗注入與 E2E 測試結果報告（階段 7）")
    add("")
    add(f"> 產生時間：{datetime.now().astimezone().strftime('%Y-%m-%d %H:%M:%S %z')}")
    add("> **本檔由程式產生，請勿手動編輯**——"
        "改動會在下次執行 `backend/scripts/failure_injection_report.py` 時被覆寫。")
    add(f"> 來源：`{RESULTS_PATH.relative_to(ROOT).as_posix()}`"
        "（由 `pytest tests/failure_injection` 在**全部通過時**寫出）")
    add("")
    add("## 一句話")
    add("")
    add(f"{len(SCENARIOS)} 個失敗情境 × {len(CHECKPOINTS)} 個檢查點 = **{total} 格**：\n")
    add(f"- **{passed} 格**由本套測試現場斷言通過")
    add(f"- **{delegated} 格**由既有測試背書（每格都指名是哪一個測試）")
    add(f"- **{len(gaps_found)} 格為已知缺口**（測出來不成立，已記待辦）")
    add(f"- {na} 格為本情境不適用（皆附理由）")
    add(f"- **{total - passed - delegated - len(gaps_found) - na} 格無結論**")
    add("")
    add("四種狀態刻意分開呈現。把「不適用」或「別的測試測過」算成「這一套測過」，"
        "會讓報告看起來比實際涵蓋得更廣——那正是這份報告想避免的事。")
    add("")
    add(f"> **對外引用請注意**：{total} 格是「每一格都有結論」，"
        f"**不等於「{total} 項全部驗證通過」**。"
        f"本套測試現場斷言的是上面第一項的 **{passed} 格**；"
        "「既有測試背書」是引用別處的測試名稱，本套的 CI job 並不執行它們；"
        "「不適用」則是明確排除。對外簡報、講稿與書面資料一律只得引用實測格數，"
        "不得把總格數說成通過數。")
    add("")

    add("## 總表")
    add("")
    header = "| 情境 | " + " | ".join(
        CHECKPOINT_LABELS[cp] for cp in CHECKPOINTS
    ) + " |"
    add(header)
    add("|---|" + "|".join([":-:"] * len(CHECKPOINTS)) + "|")
    for scenario in SCENARIOS:
        cells = []
        for checkpoint in CHECKPOINTS:
            row = table.get((scenario.id, checkpoint))
            cells.append(_STATUS_MARK.get(row["status"], "❓") if row else "❓")
        add(f"| **{scenario.id}** {scenario.name} | " + " | ".join(cells) + " |")
    add("")
    add("✅ 本套實測通過｜🔗 既有測試背書｜⚠ 已知缺口｜— 不適用（附理由）｜❓ 無結論")
    add("")

    if gaps_found:
        add("## ⚠ 已知缺口")
        add("")
        add("以下是測試**實際測出來不成立**的項目。列在這裡而不是把斷言改鬆，"
            "是因為「我們知道這裡還沒做到」與「這裡沒問題」必須分得出來。")
        add("")
        add("| 情境 | 檢查點 | 說明 |")
        add("|---|---|---|")
        for row in sorted(gaps_found, key=lambda r: (r["scenario_id"], r["checkpoint"])):
            evidence = str(row["evidence"]).replace("|", "\\|")
            add(f"| {row['scenario_id']} {row['scenario_name']} "
                f"| {CHECKPOINT_LABELS[row['checkpoint']]} | {evidence} |")
        add("")

    add("## 逐情境明細")
    add("")
    for scenario in SCENARIOS:
        add(f"### {scenario.id}　{scenario.name}")
        add("")
        add(f"{scenario.summary}")
        add("")
        add(f"- 主要驗證層：`{scenario.layer}`")
        if scenario.also_covered_by:
            add("- 既有測試亦涵蓋："
                + "、".join(f"`{ref}`" for ref in scenario.also_covered_by))
        add("")
        add("| 檢查點 | 結論 | 依據 |")
        add("|---|:-:|---|")
        for checkpoint in CHECKPOINTS:
            row = table.get((scenario.id, checkpoint))
            if not row:
                add(f"| {CHECKPOINT_LABELS[checkpoint]} | ❓ | **無結論** |")
                continue
            mark = _STATUS_MARK.get(row["status"], "❓")
            evidence = str(row["evidence"]).replace("|", "\\|")
            add(f"| {CHECKPOINT_LABELS[checkpoint]} | {mark} | {evidence} |")
        add("")

    add("## 這份報告不宣稱的事")
    add("")
    add("- 它證明的是**這些情境下系統的行為**，不是「系統不會出錯」。")
    add("- 情境以 `run_pipeline`（路徑乙，承辦人實際在用的那條）為主；"
        "`workflow_runtime`（路徑甲）僅 S09 涵蓋。兩條路徑尚未合流，"
        "見 `docs/technical/20260830_pipeline_paths_map.md`。")
    add("- 注入點在 I/O 邊界（看板載入、EMIC 取數、LLM 呼叫），"
        "**判斷邏輯全部走真的程式碼**；但這代表真實網路層的失敗樣態"
        "（TLS、逾時、部分回應）未被涵蓋。")
    add("- 瀏覽器層僅涵蓋 3 個承辦人看得到的情境，見 `tests/e2e/failure_scenarios_e2e.py`。")
    add("")

    return "\n".join(lines) + "\n"


def _comparable(text: str) -> str:
    """比對用的正規化文字：去掉產生時間那一行與行尾差異。

    產生時間每次執行都不同，拿它比會讓 `--check` 永遠失敗；其餘內容一字不差才算同步。
    """
    lines = [
        line.rstrip("\r")
        for line in text.splitlines()
        if not line.startswith("> 產生時間：")
    ]
    return "\n".join(lines).strip()


def main() -> int:
    parser = argparse.ArgumentParser(description="產生失敗注入測試結果報告")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument(
        "--check", action="store_true",
        help="只檢查有沒有缺格，不寫檔（CI 用；有缺格回非 0）",
    )
    args = parser.parse_args()

    table = load_results(RESULTS_PATH)
    gaps = find_gaps(table)

    if gaps:
        print("以下情境／檢查點沒有結論：", file=sys.stderr)
        for gap in gaps:
            print(f"  - {gap}", file=sys.stderr)
        if args.check:
            return 1

    if args.check:
        # ⚠ 只驗「有沒有缺格」不夠：Markdown 是 commit 進版控的產物，程式或測試改了
        # 卻沒重跑產生器時，報告會停在舊結論而 --check 照樣回 OK
        # （階段 7 第三輪 review M-05 實測到這件事）。這裡連報告本身是否與
        # 目前的 results.jsonl 同步一起驗。
        expected = render(table)
        try:
            actual = args.output.read_text(encoding="utf-8")
        except OSError:
            print(f"報告不存在或讀不到：{args.output}", file=sys.stderr)
            print("請執行 `python backend/scripts/failure_injection_report.py`。", file=sys.stderr)
            return 1
        if _comparable(actual) != _comparable(expected):
            print(
                f"報告與目前的 {RESULTS_PATH.name} 不同步：{args.output}",
                file=sys.stderr,
            )
            print(
                "請重跑 `pytest tests/failure_injection` 後執行 "
                "`python backend/scripts/failure_injection_report.py` 再 commit。",
                file=sys.stderr,
            )
            return 1
        print(
            f"OK：{len(SCENARIOS)} 個情境 × {len(CHECKPOINTS)} 個檢查點全部有結論，"
            "且報告與結果檔同步。"
        )
        return 0

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(render(table), encoding="utf-8")
    print(f"已產出 {args.output.relative_to(ROOT).as_posix()}")
    return 1 if gaps else 0


if __name__ == "__main__":
    raise SystemExit(main())
