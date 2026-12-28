# -*- coding: utf-8 -*-
"""山陀兒 golden 資料 → 走真 agent pipeline（A3→A4→FormatGate→A5）→ 產可發 .docx。

與 golden_auto_report.py 的差別：
    - golden_auto_report：直接 compose_markdown(narrative=人工原文) → 開場白是當年人寫的。
    - 本腳本：跑 A5（Ollama 開著）→ 開場白由生成式 LLM 產生，其餘正文仍是 composer。
      → 這是「真的走過 agent 流程」的版本，給信任度問卷測 AI 生成敘述用。

與 pipeline_dryrun.py 的差別：
    - pipeline_dryrun：觀察各 node 輸出、寫死 run_id（標題會錯）、只寫 md、不渲染 docx。
    - 本腳本：保留 build_state 的 run_id=event（標題用 report_seq 算，正確）、
      A5 body → 渲染成正式 .docx（中文報次檔名）、可選跑 Agent B 記錄分數。

⚠️ AI 開場白有變異/幻覺風險 → 批次產完務必逐份人工目視再發。

⚠ 信任邊界（階段 6 code review H-05）
--------------------------------------
本腳本是**維運／開發工具**，直接呼叫 renderer，**不經發布閘**
（`backend/services/publication_gate.py`），因此可以產出與正式公文同格式的 DOCX。

這是刻意的：它由人在主機上執行，屬於受信任邊界。但這個邊界只有在下列條件成立時
才站得住，部署時必須確認：

1. **dashboard／服務帳號不得有執行本腳本的權限**（不可從 HTTP 端點、排程或
   任何自動化流程間接呼叫）。
2. 它的產出目錄**不得**被當成正式公文的交付來源——正式交付只走
   `/api/report-docx` 的發布閘＋`/api/board/download` 的交付憑證。


用法：
    python -m backend.scripts.golden_pipeline_report --event 山陀兒 --seq 21
    python -m backend.scripts.golden_pipeline_report --event 山陀兒 --all
    （加 --score 連 Agent B 一起跑並存 scorecard；預設不跑以節省時間）
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import time
from pathlib import Path

# 嵌入模型強制離線（A4 沒快取就略過，不卡下載）；docx 標題不依賴 A4，故可接受。
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
os.environ.setdefault("OLLAMA_MODEL", "gemma4:12b")  # settings 預設 llama3.2 本機未裝

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import backend.config as cfg  # noqa: E402

# Ollama 真實設定（A5 開場白要靠它）；env 可蓋過。
for _k, _v in (
    ("OLLAMA_MODEL", os.getenv("OLLAMA_MODEL", "gemma4:12b")),
    ("OLLAMA_TIMEOUT", float(os.getenv("OLLAMA_TIMEOUT", "180"))),
    ("OLLAMA_MAX_RETRIES", int(os.getenv("OLLAMA_MAX_RETRIES", "2"))),
):
    try:
        setattr(cfg.settings, _k, _v)
    except Exception:
        pass

from backend.scripts._safe_paths import (  # noqa: E402
    resolve_under,
    safe_child,
    sequence_filename,
    validate_component,
)
from backend.scripts.golden_auto_report import _find_golden, build_state  # noqa: E402
from backend.scripts.pipeline_dryrun import adapt_evidence  # noqa: E402
from backend.services.report_renderer import render_markdown_to_docx  # noqa: E402

# 中文報次（檔名用）；對齊人工版檔名「山陀兒颱風(第X報-NN時)」。
_CN = "零一二三四五六七八九十"
# 從 body H1「…(第二十一報-15時)」抓小時數字。
_HOUR_RE = re.compile(r"報-(\d{1,2})時")


def _int_to_cn(n: int) -> str:
    if n <= 10:
        return _CN[n]
    if n < 20:
        return "十" + _CN[n - 10]
    return _CN[n // 10] + "十" + (_CN[n % 10] if n % 10 else "")


# ── 開場白守衛：7B 偶爾暴走（幻覺錯颱風 / 跳出公文角色 / 亂碼 / 簡體）──────────
_OPENING_RE = re.compile(r"彙整時間：[^\n]*\n+(.*?)\n+## 災情簡要", re.S)
_BAD_PHRASES = ("根據您", "感謝您", "您好", "各位市民朋友", "提供的資訊", "提供的詳細",
                "綜述", "本訊息", "我可以", "請問", "如下：", "以下為", "概述")
_BAD_TOKENS = ("}}", "{1}", "{0}", "}>", "><", "{{")
# 已知被幻覺出來的其他颱風名（belt-and-suspenders；未知名靠引號檢查擋）
_WRONG_TYPHOONS = ("莫蘭蒂", "山竹", "尼格", "巴泰", "梅姬", "尼伯特", "莫拉克", "蘇拉")
_QUOTED_NAME_RE = re.compile(r"[「『“”\"]([一-鿿]{2,5})[」』“”\"]")
_YEAR_RE = re.compile(r"20(1\d|2[0-3])年")


def _extract_opening(body: str) -> str:
    """抓 body 中「壹、災情簡要」之前的開場白段落（沒有就回空字串）。"""
    m = _OPENING_RE.search(body or "")
    return (m.group(1).strip().replace("\n", " ") if m else "")


def _opening_looks_bad(op: str) -> bool:
    """判定 AI 開場白是否暴走 → True 表示該退回人工原文。

    None/空（composer 官話 fallback）視為正常（不退）。偵測：聊天機器人用語、
    template 亂碼、markdown 結構、非當年年份、提到非「山陀兒」的颱風引號名。
    """
    if not op:
        return False
    if any(p in op for p in _BAD_PHRASES):
        return True
    if any(t in op for t in _BAD_TOKENS):
        return True
    if any(w in op for w in _WRONG_TYPHOONS):
        return True
    if "###" in op or "**" in op:  # 開場白不該有 markdown 標題/粗體
        return True
    if _YEAR_RE.search(op):
        return True
    if "颱風" in op:  # 引號內颱風名若非山陀兒 → 幻覺
        for m in _QUOTED_NAME_RE.finditer(op):
            if "山陀兒" not in m.group(1):
                return True
    return False


def _title_hour(state: dict) -> str:
    """從 cutoff / compiled_time 取 HH（與 composer 同源），失敗回 ??。"""
    ts = state.get("compiled_time") or ""
    if isinstance(ts, str) and "T" in ts:
        try:
            return f"{int(ts.split('T')[1][:2]):02d}"
        except (ValueError, IndexError):
            pass
    dsv = state.get("d_state_vector") or {}
    ts = dsv.get("timestamp") or ""
    if isinstance(ts, str) and "T" in ts:
        try:
            return f"{int(ts.split('T')[1][:2]):02d}"
        except (ValueError, IndexError):
            pass
    return "??"


def _out_dirs(event_dir: Path) -> tuple[Path, Path]:
    """回傳 (md 工作產出 dir, 可發 docx dir)，依 LLM_PROVIDER 分流。

    Gemini 版另存新資料夾，**不蓋** Ollama 版（_pipeline_report）/ 人工開場白版（問卷用/）。
    """
    event_dir = resolve_under(event_dir, ROOT, label="golden event directory")
    if os.getenv("LLM_PROVIDER", "ollama").lower() == "gemini":
        return (
            safe_child(event_dir, "_pipeline_report_gemini", label="pipeline output directory"),
            safe_child(event_dir, "問卷用_Gemini版", label="pipeline docx directory"),
        )
    output = safe_child(event_dir, "_pipeline_report", label="pipeline output directory")
    return output, output


def run(event: str, seq: int, do_score: bool = False) -> tuple[Path, bool]:
    event_name = validate_component(event, label="event")
    xlsx = _find_golden(event_name)
    event_dir = resolve_under(xlsx.parent.parent, ROOT, label="golden event directory")
    state = build_state(xlsx, seq, event_name)  # run_id=event → 標題用 report_seq，正確
    state["event_name"] = f"{event_name}颱風"  # 餵給 A5 開場白生成 → 寫「山陀兒颱風」非「第×號」
    # golden 的歷史時刻（統計截止/彙整）：adapt_evidence 把證據時間改成「現在」以過
    # Format Gate 新鮮度檢查，A4 會據此重算 d_state_vector.timestamp → 標題會變成現在
    # 的小時。先存歷史值，A4 後還原，讓標題/時間列忠實呈現 golden 的歷史時刻。
    _golden_cutoff = (state.get("d_state_vector") or {}).get("timestamp")
    _golden_compiled = state.get("compiled_time")
    state["raw_evidence"] = adapt_evidence(state.get("raw_evidence", []), seq)
    state.setdefault("active_errors", [])

    # ── A3 異常稽核（規則）──
    from backend.agents.a3_anomaly_auditor import a3_anomaly_auditor
    upd = a3_anomaly_auditor(state)
    errs = upd.get("active_errors") or []
    state["active_errors"] = state["active_errors"] + errs
    state["hard_gate_triggered"] = upd.get("hard_gate_triggered", False)

    # ── A4 脈絡（嵌入；離線失敗就空 chunks，不影響正文）──
    try:
        from backend.agents.a4_context_manager import a4_context_manager
        state.update(dict(a4_context_manager(state)))
    except Exception as ex:  # noqa: BLE001
        state["evidence_chunks"] = []
        sys.stderr.write(f"  [seq {seq}] A4 略過（{type(ex).__name__}）\n")

    # A4 用「現在」的證據時間重算了 d_state_vector.timestamp → 還原成 golden 歷史時刻，
    # 讓 composer 標題小時（取自 cutoff）與時間列忠實對應人工版（如第二十一報-15時）。
    if _golden_cutoff:
        state.setdefault("d_state_vector", {})["timestamp"] = _golden_cutoff
    if _golden_compiled:
        state["compiled_time"] = _golden_compiled

    # ── Format Gate（規則）──
    from backend.agents.format_validation_gate import format_validation_gate
    state.update(dict(format_validation_gate(state)))

    # ── A5 起草（開場白＝Ollama 生成）──
    from backend.agents.a5_drafting_specialist import a5_drafting_specialist
    state.update(dict(a5_drafting_specialist(state)))
    draft = state.get("draft_report")
    if not draft or not draft.get("body"):
        raise RuntimeError(f"seq {seq}：A5 未產出 body（draft_report={draft!r}）")
    body = draft["body"]

    # 守衛：開場白暴走（7B 幻覺）或「空白」（Gemini 配額耗盡回空值）→ 退回人工原文開場白
    # （deterministic 重組，不再呼叫 LLM）。空白會讓報告少了「壹.災情簡要」前的導言段，
    # 屬降級而非正常，故與「暴走」一視同仁退回人工原文，確保每報都有開場白。
    fell_back = False
    _opening = _extract_opening(body)
    if _opening_looks_bad(_opening) or not _opening:
        from backend.agents.a5_drafting_specialist import _to_traditional
        from backend.services.report_composer import compose_markdown
        body = _to_traditional(compose_markdown(state, narrative=state.get("_narrative") or None))
        fell_back = True

    out_dir, docx_dir = _out_dirs(event_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    docx_dir.mkdir(parents=True, exist_ok=True)
    md_path = safe_child(out_dir, sequence_filename(seq, ".md"), label="pipeline report filename")
    with io.open(md_path, "w", encoding="utf-8") as f:
        f.write(body)
    # 檔名小時直接由 body H1 解析 → 保證檔名與報告標題永遠一致（composer 取 cutoff，
    # 各報 cutoff/彙整可能不同；不自行重算以免兩處兜不攏）。
    h1 = body.splitlines()[0] if body else ""
    m = _HOUR_RE.search(h1)
    hour = m.group(1) if m else _title_hour(state)
    docx_path = safe_child(
        docx_dir, f"山陀兒颱風(第{_int_to_cn(seq)}報-{hour}時).docx",
        label="pipeline docx filename",
    )
    from backend.services.report_composer import collect_report_sources
    render_markdown_to_docx(
        body,
        str(docx_path),
        workflow_run_id=state.get("run_id"),
        sources=collect_report_sources(state.get("raw_evidence") or []),
    )

    sys.stderr.write(
        f"[seq {seq:02d}] A3異常{len(errs)}/hard_gate={state['hard_gate_triggered']}"
        f" FormatGate={state.get('format_gate_passed')}"
        f" body={len(body)}字{' [開場白退回人工原文]' if fell_back else ''}\n"
        f"   標題: {h1}\n"
        f"   → {docx_path.name}\n"
    )

    if do_score:
        from backend.agents.agent_b_scorer import agent_b_scorer
        state.update(dict(agent_b_scorer(state)))
        sc = state.get("scorecard")
        if sc:
            sp = safe_child(
                out_dir, sequence_filename(seq, "_scorecard.json"), label="scorecard filename"
            )
            with io.open(sp, "w", encoding="utf-8") as fh:
                json.dump(sc, fh, ensure_ascii=False, indent=2, default=str)
            sys.stderr.write(
                f"   Agent B: {sc.get('overall_weighted_score')} ({sc.get('verdict')})\n"
            )
        else:
            sys.stderr.write("   Agent B: scorecard=None（LLM 不可用）\n")
    return docx_path, fell_back


def main() -> int:
    ap = argparse.ArgumentParser(description="golden → 真 pipeline（A5 AI 開場白）→ 可發 docx")
    ap.add_argument("--event", required=True)
    ap.add_argument("--seq", type=int)
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--score", action="store_true", help="連 Agent B 一起跑並存 scorecard")
    ap.add_argument("--provider", choices=["ollama", "gemini"], default="ollama",
                    help="開場白生成供應商；gemini 走雲端（需 $env:GEMINI_API_KEY）")
    ap.add_argument("--gemini-model", default=os.getenv("GEMINI_MODEL", "gemini-flash-latest"))
    ap.add_argument("--delay", type=float, default=None,
                    help="每報間隔秒數；gemini 免費層預設 4s 以避 RPM 429，ollama 預設 0")
    a = ap.parse_args()

    # 供應商分流：gemini 時設環境變數讓 a5._call_ollama_raising 走 Gemini。
    # 金鑰一律走 $env:GEMINI_API_KEY（不寫進任何檔案）；缺則直接報錯。
    if a.provider == "gemini":
        if not os.environ.get("GEMINI_API_KEY"):
            ap.error("provider=gemini 需先設環境變數 GEMINI_API_KEY（PowerShell: $env:GEMINI_API_KEY='...'）")
        os.environ["LLM_PROVIDER"] = "gemini"
        os.environ["GEMINI_MODEL"] = a.gemini_model
        sys.stderr.write(f"[provider] Gemini（model={a.gemini_model}）→ 輸出 問卷用_Gemini版\n")
    delay = a.delay if a.delay is not None else (4.0 if a.provider == "gemini" else 0.0)

    if a.all:
        from openpyxl import load_workbook

        from backend.scripts.golden_auto_report import _rows
        xlsx = _find_golden(a.event)
        wb = load_workbook(xlsx, data_only=True)
        seqs = sorted({r["seq"] for r in _rows(wb, "報次總表") if r.get("seq") is not None})
    elif a.seq is not None:
        seqs = [a.seq]
    else:
        ap.error("需指定 --seq N 或 --all")

    ai_seqs: list[int] = []      # 真用 AI（Gemini/Ollama）開場白的報次
    fallback_seqs: list[int] = []  # 開場白暴走 → 退回人工原文的報次
    for i, s in enumerate(seqs):
        _, fell_back = run(a.event, s, do_score=a.score)
        (fallback_seqs if fell_back else ai_seqs).append(s)
        if delay and i < len(seqs) - 1:
            time.sleep(delay)

    sys.stderr.write(
        f"\n完成 {len(seqs)} 報（provider={a.provider}）。\n"
        f"  ✅ AI 開場白（{len(ai_seqs)} 報）：{ai_seqs}\n"
        f"  ↩️ 退回人工原文 fallback（{len(fallback_seqs)} 報）：{fallback_seqs}\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
