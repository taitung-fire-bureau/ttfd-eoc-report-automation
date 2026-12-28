"""
STT End-to-End Runner（TODO-C1）

語音轉文字（STT）測試 —
原 32 組 STT 對照表已存在於 agent_rules.yaml，但缺實際語音 → 文字 → 修正的 e2e 驗證。

設計選擇：
本地端無 Whisper / 雲端 STT API（採購未到位、語音檔涉個資未取得），
因此本 runner 採**雙模式**：

1. **Synthetic 模式（預設）**：吃一段「模擬 STT 輸出」的純文字（含已知錯字），
   套用 apply_stt_corrections，回報修正 / 剩餘 suspicious / 對照表覆蓋度。
   驗證重點：「規則庫接得到 STT 輸出」這一段管線。
2. **Whisper 模式**：吃 Whisper / Faster-Whisper / Vosk 等開源工具產出的 JSON
   transcript（`{ "text": "...", "segments": [...] }` 格式），相同流程處理。
   待後續取得實際語音檔 + 設定 Whisper 後啟用，不需改 runner 程式碼。

使用方式：
    # synthetic 模式（短測 / CI）
    python tools/stt_e2e_runner.py --transcript "三陀兒颱風影響北南鄉..."

    # 從檔案讀
    python tools/stt_e2e_runner.py --transcript-file tests/integration/fixtures/stt/typhoon_briefing_synthetic.txt

    # Whisper JSON
    python tools/stt_e2e_runner.py --whisper-json <path>

輸出：JSON 格式報告
{
  "input": "...",
  "corrected": "...",
  "corrections_applied": [...],
  "coverage": {"total_categories": 5, "hit_categories": ["typhoon","township",...]},
  "remaining_suspect": [...]   # 仍含未在表內的可疑字詞（heuristic）
}
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Iterable

# 讓 runner 可直接 python 執行（非 module）
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from backend.services.rules_library import (  # noqa: E402
    apply_stt_corrections,
    load_rules,
)

logger = logging.getLogger(__name__)


# ── 可疑字詞偵測（heuristic）───────────────────────────────


def _detect_suspect_terms(text: str) -> list[str]:
    """偵測「看起來像 STT 錯字、但不在對照表內」的可疑字詞。

    目前實作為 placeholder — 無 phonetic / 注音 similarity 模組支撐，
    naive substring heuristic 噪音率過高（會誤報所有與 token 共首字的合法詞）。
    待後續引入：
    - jieba 切詞 + 注音相似度（dragonmapper / pypinyin）
    - Whisper segment-level confidence < 0.7 才標記
    - 上下文 LLM rerank

    返回空 list 表示「目前無啟用 suspect 偵測」 — 不代表沒有可疑字。
    Caller 應結合 reviewer 人工檢視。
    """
    _ = load_rules()  # 載入確保 rules 可讀
    return []


# ── 主流程 ────────────────────────────────────────────────


def run_stt_e2e(transcript: str) -> dict:
    """執行 STT e2e 修正流程。

    Args:
        transcript: 原始 STT 文字輸出（可能含錯字）

    Returns:
        報告 dict，包含修正內容 / 對照表覆蓋 / 剩餘可疑字
    """
    rules = load_rules()
    available_corrections = rules.get("stt_corrections", []) or []
    total_categories = sorted({entry.get("category", "")
                               for entry in available_corrections
                               if entry.get("category")})

    corrected, applied = apply_stt_corrections(transcript)
    hit_categories = sorted({a.get("category", "") for a in applied
                             if a.get("category")})

    suspects = _detect_suspect_terms(corrected)

    return {
        "input": transcript,
        "corrected": corrected,
        "corrections_applied": applied,
        "coverage": {
            "available_entries": len(available_corrections),
            "applied_count": len(applied),
            "total_categories": total_categories,
            "hit_categories": hit_categories,
        },
        "remaining_suspect": suspects,
    }


def run_from_whisper_json(json_path: Path) -> dict:
    """從 Whisper / Faster-Whisper JSON transcript 跑 e2e。"""
    data = json.loads(json_path.read_text(encoding="utf-8"))
    text = data.get("text") or "".join(
        seg.get("text", "") for seg in data.get("segments", [])
    )
    return run_stt_e2e(text)


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="STT e2e runner")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--transcript", help="原始 STT 文字（quote 起來）")
    group.add_argument(
        "--transcript-file",
        type=Path,
        help="從文字檔讀（utf-8）",
    )
    group.add_argument(
        "--whisper-json",
        type=Path,
        help="Whisper / Faster-Whisper JSON transcript 檔",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="輸出 JSON 報告檔路徑（缺省印到 stdout）",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="只輸出 JSON，不印 summary",
    )
    args = parser.parse_args(argv)

    if args.transcript:
        report = run_stt_e2e(args.transcript)
    elif args.transcript_file:
        text = args.transcript_file.read_text(encoding="utf-8")
        report = run_stt_e2e(text)
    else:
        report = run_from_whisper_json(args.whisper_json)

    out = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(out, encoding="utf-8")

    if not args.quiet:
        cov = report["coverage"]
        print(
            f"[STT e2e] 套用 {cov['applied_count']}/{cov['available_entries']} 條修正；"
            f"涵蓋 {len(cov['hit_categories'])}/{len(cov['total_categories'])} 類；"
            f"剩餘可疑 {len(report['remaining_suspect'])} 個"
        )
        if args.output:
            print(f"[STT e2e] 詳細報告已寫到 {args.output}")
        else:
            print(out)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
