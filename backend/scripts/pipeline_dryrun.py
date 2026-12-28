# -*- coding: utf-8 -*-
"""用完即丟：抽單報 golden 資料，直接依序呼叫 A3→A4→FormatGate→A5→AgentB，
觀察各階段真實輸出（這台無 Ollama → 預期 A5 開場白退官話、Agent B degrade）。

不經 LangGraph 編譯/interrupt，直接呼叫 node 函式逐段印出（dry-run 觀察用）。
golden raw_evidence 沒有 A1/A2 才有的 evidence_id/sha256/時間欄位 → 先用 adapter 包成
合法 EvidenceMetadata，否則 A3 會以格式錯誤直接擋下、到不了後面。
輸出到 _pipeline_dryrun/，不覆蓋 _auto_report。

用法：python -m backend.scripts.pipeline_dryrun --event 山陀兒 --seq 21
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import sys
from pathlib import Path

# 嵌入模型強制離線 → 沒快取就快速失敗，不要卡在下載
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import backend.config as cfg  # noqa: E402
from backend.scripts._safe_paths import (  # noqa: E402
    resolve_under,
    safe_child,
    sequence_filename,
    validate_component,
)
from backend.scripts.golden_auto_report import _find_golden, build_state  # noqa: E402

# Ollama 設定：這台若有 Ollama 就用真實設定跑出 Agent B 真分數。
# 預設模型 gemma4:12b（settings 預設 llama3.2 本機未裝）；皆可用 env 蓋過。
# 若在無 Ollama 機器，設 PIPELINE_DRYRUN_NO_OLLAMA=1 退回快速失敗模式。
if os.getenv("PIPELINE_DRYRUN_NO_OLLAMA") == "1":
    _ollama: tuple[tuple[str, object], ...] = (("OLLAMA_MAX_RETRIES", 0), ("OLLAMA_RETRY_WAIT", 0), ("OLLAMA_TIMEOUT", 2))
else:
    _ollama = (
        ("OLLAMA_MODEL", os.getenv("OLLAMA_MODEL", "gemma4:12b")),
        ("OLLAMA_TIMEOUT", float(os.getenv("OLLAMA_TIMEOUT", "180"))),
        ("OLLAMA_MAX_RETRIES", int(os.getenv("OLLAMA_MAX_RETRIES", "2"))),
    )
for _k, _v in _ollama:
    try:
        setattr(cfg.settings, _k, _v)
    except Exception:
        pass

from backend.isa.primitives import now_taipei, to_iso8601  # noqa: E402

_SRC_MAP = {"CWA_API": "CWA", "Fire_Dept_Scraper": "FIRE", "Diff_Log": "DIFF"}


def adapt_evidence(raw: list, seq: int) -> list:
    """把 golden raw_evidence 包成 A1/A2 會產的合法 EvidenceMetadata。

    時間用「現在」→ 通過 Format Gate 的 ±24hr 新鮮度檢查；
    （真實 2024-09 歷史資料會被該檢查擋下，屬另一個 adapter 議題，這裡先用現在時間聚焦主線。）
    """
    now_iso = to_iso8601(now_taipei())
    out = []
    for i, ev in enumerate(raw, 1):
        st = ev.get("source_type", "Fire_Dept_Scraper")
        src = _SRC_MAP.get(st, "FIRE")
        content = ev.get("content")
        if isinstance(content, dict):
            summary = content.get("content") or "；".join(
                f"{k}={v}" for k, v in content.items() if v
            )
        else:
            summary = str(content or "")
        payload = json.dumps(content, ensure_ascii=False, sort_keys=True, default=str)
        out.append({
            **ev,
            "evidence_id": f"EVD-20240901-{src}-{i:03d}",
            "source_type": st,
            "source_path": f"golden://seq{seq}/{i}",
            "observation_time": now_iso,
            "collection_time": now_iso,
            "sha256_hash": hashlib.sha256(payload.encode("utf-8")).hexdigest(),
            "content_summary": (summary or "")[:200],
        })
    return out


def _hr(t: str) -> None:
    print("\n" + "=" * 72)
    print(f"  {t}")
    print("=" * 72)


def run(event: str, seq: int) -> None:
    event_name = validate_component(event, label="event")
    xlsx = _find_golden(event_name)
    event_dir = resolve_under(xlsx.parent.parent, ROOT, label="golden event directory")
    state = build_state(xlsx, seq, event_name)
    state["run_id"] = "RUN-20240901150000-000001"
    state["raw_evidence"] = adapt_evidence(state.get("raw_evidence", []), seq)
    state.setdefault("active_errors", [])
    print(f"報次 seq={seq}；注入 raw_evidence {len(state['raw_evidence'])} 筆（已包成合法 Evidence）")

    # ── A3 ──
    _hr("A3 異常稽核（純規則，不用 AI）")
    from backend.agents.a3_anomaly_auditor import a3_anomaly_auditor
    upd = a3_anomaly_auditor(state)
    errs = upd.get("active_errors") or []
    state["active_errors"] = state["active_errors"] + errs
    state["hard_gate_triggered"] = upd.get("hard_gate_triggered", False)
    print(f"  新增異常 {len(errs)} 筆；hard_gate_triggered={state['hard_gate_triggered']}")
    for e in errs[:8]:
        print(f"   - [{e.get('code')}/{e.get('severity')}] {e.get('description')}")
    if len(errs) > 8:
        print(f"   …（還有 {len(errs) - 8} 筆）")
    print(f"  → 真實路由：{'Hard Gate（人工）' if state['hard_gate_triggered'] else 'A4'}（dry-run 仍續跑）")

    # ── A4 ──
    _hr("A4 脈絡（嵌入模型=ML；狀態數學=規則）")
    try:
        from backend.agents.a4_context_manager import a4_context_manager
        upd = a4_context_manager(state)
        state.update(dict(upd))
        chunks = state.get("evidence_chunks") or []
        dsv = state.get("d_state_vector") or {}
        rainfall_towns = len(dsv.get("rainfall", {}))
        print(f"  evidence_chunks={len(chunks)} 筆；d_state rainfall 鄉鎮={rainfall_towns}")
    except Exception as ex:  # noqa: BLE001
        state["evidence_chunks"] = []
        print(f"  ⚠️ A4 失敗（多半=嵌入模型離線未快取）：{type(ex).__name__}: {ex}")

    # ── Format Gate ──
    _hr("Format Gate 格式驗證（純規則，不用 AI）")
    from backend.agents.format_validation_gate import format_validation_gate
    upd = format_validation_gate(state)
    state.update(dict(upd))
    print(f"  format_gate_passed={state.get('format_gate_passed')}；verdict={state.get('format_gate_verdict')}")
    for f in (state.get("format_gate_failures") or [])[:8]:
        print(f"   - {f}")
    print(f"  → 真實路由：{'A5' if state.get('format_gate_passed') else 'Hard Gate（人工）'}（dry-run 仍續跑）")

    # ── A5 ──
    _hr("A5 起草（主體=確定性 composer；開場白=生成式 LLM，可選）")
    from backend.agents.a5_drafting_specialist import a5_drafting_specialist
    upd = a5_drafting_specialist(state)
    state.update(dict(upd))
    draft = state.get("draft_report")
    if draft:
        body = draft.get("body", "")
        print(f"  draft 產出 OK；title={draft.get('title')!r}")
        print(f"  body 長度={len(body)} 字；model_version={draft.get('model_version')}")
        print("  （Ollama 沒開 → 開場白應為 composer 官話 fallback，非 AI 生成）")
        out_dir = safe_child(event_dir, "_pipeline_dryrun", label="dry-run output directory")
        out_dir.mkdir(parents=True, exist_ok=True)
        op = safe_child(out_dir, sequence_filename(seq, "_pipeline.md"), label="dry-run report filename")
        with io.open(op, "w", encoding="utf-8") as fh:
            fh.write(body)
        print(f"  → 已寫 {op}")
    else:
        print("  ⚠️ draft_report=None（A5 降級）")

    # ── Agent B ──
    _hr("Agent B 評分（四維度全靠生成式 LLM=Ollama）")
    from backend.agents.agent_b_scorer import agent_b_scorer
    upd = agent_b_scorer(state)
    state.update(dict(upd))
    sc = state.get("scorecard")
    print(f"  scorecard={'有' if sc else 'None'}；human_review_required={state.get('human_review_required')}")
    if sc:
        _W = {"faithfulness": 0.40, "context_recall": 0.25, "answer_relevancy": 0.20, "coherence": 0.15}
        _T = {"faithfulness": 0.70, "context_recall": 0.65, "answer_relevancy": 0.60, "coherence": 0.60}
        _NAME = {"faithfulness": "數據準確度", "context_recall": "資料覆蓋完整度",
                 "answer_relevancy": "語氣符合度", "coherence": "邏輯連貫性"}
        print(f"   overall_weighted={sc.get('overall_weighted_score')}  verdict={sc.get('verdict')}  通過門檻={sc.get('passing_threshold')}")
        print("   ── 四維度（score / 單項門檻 / 權重）──")
        for d in ("faithfulness", "context_recall", "answer_relevancy", "coherence"):
            v = sc.get(d)
            mark = "✅" if (v is not None and v >= _T[d]) else "⚠️"
            print(f"   {mark} {d:<17} {_NAME[d]}  score={v}  (門檻{_T[d]} / 權重{_W[d]})")
        if sc.get("failed_reasons"):
            print(f"   失敗原因：{sc.get('failed_reasons')}")
        out_dir = safe_child(event_dir, "_pipeline_dryrun", label="dry-run output directory")
        out_dir.mkdir(parents=True, exist_ok=True)
        sp = safe_child(out_dir, sequence_filename(seq, "_scorecard.json"), label="scorecard filename")
        with io.open(sp, "w", encoding="utf-8") as fh:
            json.dump(sc, fh, ensure_ascii=False, indent=2, default=str)
        print(f"   → scorecard 已寫 {sp}")
    else:
        print("  → Ollama 不可用 → 四維度評分取不到分 → 直接標 human_review_required（這正是這台的限制）")

    _hr("結論")
    print("  規則/嵌入類（A3 / Format Gate / A4 嵌入）能跑出真實結果；")
    print("  生成式 LLM 類（A5 開場白 / Agent B 評分）因這台無 Ollama 而退化。")


def main() -> int:
    ap = argparse.ArgumentParser(description="單報 dry-run：逐 node 跑完整 pipeline 觀察")
    ap.add_argument("--event", required=True)
    ap.add_argument("--seq", type=int, required=True)
    a = ap.parse_args()
    run(a.event, a.seq)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
