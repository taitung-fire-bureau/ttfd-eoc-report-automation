"""
A5 Drafting Specialist — 報告草稿生成 Agent
依據：docs/architecture/agent_specs.md
BDD：features/a5_drafting_specialist.feature
TDD：tests/unit/test_a5_drafting_specialist.py

職責（2026-05-27 重構：對齊人工版《鳳凰颱風處置報告》）：
1. 從 EOCState 讀取 raw_evidence / d_state_vector
2. 以 backend/services/report_composer.compose_markdown() **deterministically** 組裝
   完整處置報告（壹~捌、矩陣表格、蒲福風級/雨量分級換算、官話填空、不含 EVD 代碼）
3. （可選、best-effort）呼叫本地 Ollama 產生「壹、災情簡要」開頭敘述，潤飾後注入；
   Ollama 不可用時退回 composer 的 deterministic 官話 —— 草稿一律可產出（不再回 None）
4. 從 evidence_chunks 組裝機器可讀 sources 清單（供稽核/handoff；不渲染進正文）
5. 回傳 DraftReport dict（title / body / sources / generated_at + 版本/指紋欄位）
"""

import hashlib
import logging
import os
import time
from typing import List, Optional

from backend.config import settings
from backend.graph.state import EOCState
from backend.isa.primitives import (
    build_agent_timeout_error,
    call_gemini_chat,
    call_ollama_chat,
    fetch_with_retry,
    is_agent_inference_timeout,
    now_taipei,
    to_iso8601,
)
from backend.models.evidence import SourceDescriptor
from backend.models.report import DraftReport as DraftReportModel
from backend.services.handoff_integrity import (
    VERIFIED,
    compute_evidence_fingerprint,
)
from backend.services.report_composer import (
    clean_evidence_codes,
    collect_report_sources,
    compose_markdown,
    compose_markdown_with_values,
)
from backend.services.value_provenance import (
    build_narrative_error,
    build_value_index,
    check_narrative_numbers,
)

logger = logging.getLogger(__name__)


def _build_generation_version_id(
    run_id: str, retry_count: int, body_preview: str, generated_at: str
) -> str:
    """B4: 組裝 generation_version_id。

    格式：GEN-<run_id>-<retry>-<sha8>
    sha8 = sha256(body[:200] + generated_at + OLLAMA_MODEL)[:8] — 同一份草稿可重現，
    換 retry/model/timestamp 任一即得不同 id。
    """
    payload = f"{body_preview[:200]}|{generated_at}|{settings.OLLAMA_MODEL}"
    sha8 = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:8]
    safe_run = run_id or "UNKNOWN"
    return f"GEN-{safe_run}-{int(retry_count or 0)}-{sha8}"


# ── 系統 Prompt（僅用於「壹、災情簡要」開頭敘述潤飾）─────────────────
# 註：報告的章節結構、表格、數據換算皆由 report_composer deterministically 產生，
# 不交給 LLM；LLM 僅負責把災情看板事件寫成一句通順的公文式開場白。

_SYSTEM_PROMPT = """\
你是臺東縣災害應變中心的報告撰寫員。請依使用者提供的災情看板事件，寫出「一到三句」
繁體中文、政府公文語氣的『災情簡要開場白』。

規則：
1. 只寫開場白本身，不要標題、不要分項編號、不要表格、不要任何說明或免責文字。
2. 一律繁體中文（臺灣用字），語氣正式客觀；數字用半形阿拉伯數字。
3. 嚴禁杜撰未提供的數據或事件；無明確災情時就寫一句概況即可。
4. 不要輸出任何 [EVD-...] 之類的代碼。
"""


# ── LangGraph Node ──────────────────────────────────────────────

def a5_drafting_specialist(state: EOCState) -> dict:
    """
    A5 Drafting Specialist LangGraph Node

    輸入：
        - state["raw_evidence"]：A1/A2 原始證據（雨量/風速/災情，含完整數值）
        - state["d_state_vector"]：含 timestamp（統計截止）
        - state["evidence_chunks"]：A4 嵌入後的 Evidence（供 sources 清單）
        - state["run_id"] / state["report_seq"]

    輸出：
        - draft_report: DraftReport dict（deterministic，必有；Pydantic 驗證失敗才回 None）
        - draft_verification: 起草當下的 VERIFIED 快照
    """
    run_id: str = state.get("run_id", "")
    evidence_chunks: list = state.get("evidence_chunks") or []
    raw_evidence: list = state.get("raw_evidence") or []

    logger.info(f"[A5] 開始生成報告草稿，run_id={run_id}，"
                f"raw_evidence={len(raw_evidence)} 筆，evidence_chunks={len(evidence_chunks)} 筆")

    # 1. （可選、best-effort）LLM 產生「壹、災情簡要」開場白；失敗即 None（不阻斷）。
    #    event_hint：可選的事件名提示（如「山陀兒颱風」），讓開場白寫出正確颱風名而非
    #    「第×號」。live 執行未帶 state["event_name"] → None → 行為與原本完全相同。
    _t0 = time.monotonic()
    narrative, opening_source = _generate_narrative(raw_evidence, state.get("event_name"))
    # E004：開場白 LLM 推論若耗時 ≥ AGENT_TIMEOUT_SEC，標記 P3（不阻擋；草稿仍 deterministic 產出）
    _elapsed = time.monotonic() - _t0
    _slow_errors = (
        [build_agent_timeout_error("A5", _elapsed)]
        if is_agent_inference_timeout(_elapsed) else []
    )
    if _slow_errors:
        logger.warning("[A5] 開場白推論耗時 %.1fs ≥ 閾值，標記 E004（P3 不阻擋）", _elapsed)

    # 2. deterministic 組裝完整報告（壹~捌、矩陣、換算、官話、無 EVD）。
    #
    # 階段 5（DEVLOG-061）：先「不帶開場白」組一次，用得到的數值追溯去驗開場白裡的數字。
    # 順序不能顛倒——要先知道「這份報告有哪些合法數字」，才驗得了 AI 有沒有多編一個。
    #
    # 這是差距表 C25 的落地：報告主體本來就由程式組裝、AI 碰不到；唯一能編數字的地方
    # 就是這段自然語言開場白。驗不過就整段丟掉、退回程式版官話（手法同 QA 機器人 C7），
    # **不試圖修補 AI 的句子**。
    _, _base_trace = compose_markdown_with_values(state, narrative=None)
    narrative_errors: list = []
    if narrative:
        _index = build_value_index(_base_trace, state.get("manual_value_entries") or [])
        _ok, _offending = check_narrative_numbers(narrative, _index)
        if not _ok:
            logger.warning(
                "[A5] 開場白出現無來源數字 %s，已退回程式版開場白（E017/P3 不阻擋）",
                [item.get("rendered") for item in _offending],
            )
            narrative_errors = [build_narrative_error(_offending)]
            narrative = None
            opening_source = "fallback_unsourced_number"

    from backend.services.action_evidence import build_action_evidence
    from backend.services.action_organizer import organize_actions, apply_action_order
    action_evidence = build_action_evidence(state)
    action_organization = organize_actions(action_evidence, enabled=bool(state.get("organize_actions"))
        and os.getenv("EOC_ACTION_ORGANIZATION", "on").lower() != "off")
    try:
        drafting_state = apply_action_order(state, action_evidence, action_organization)
    except (ValueError, KeyError, IndexError, TypeError):
        drafting_state = state
        action_organization.update(status="fallback", applied=False,
                                  issues=["整理結果與產稿來源不一致，保留完整原始排列"])
    body, value_trace = compose_markdown_with_values(drafting_state, narrative=narrative)
    report_sources = _merge_report_sources(
        state.get("report_sources") or [],
        collect_report_sources(raw_evidence),
    )

    # 3. 強制轉繁體（台灣用字）：保險（composer 內容已為繁體，narrative 也已轉）。
    body = _to_traditional(body)
    # 用字轉換可能改變字數；只在系統產稿階段重新定位，人工修訂不得套用。
    from backend.services.report_value_contract import bind_report_locations
    for record in value_trace:
        if record.get("table_headers"):
            record["table_headers"] = [_to_traditional(h) for h in record["table_headers"]]
        if record.get("chapter"):
            record["chapter"] = _to_traditional(record["chapter"])
        if record.get("text_anchor"):
            record["text_anchor"] = _to_traditional(record["text_anchor"])
    value_trace = bind_report_locations(body, value_trace)

    # 4. 從 evidence_chunks 組裝機器可讀 sources（供稽核/handoff；不進正文）。
    sources = _append_structured_source_citations(
        _sources_from_chunks(evidence_chunks),
        report_sources,
    )

    # 5. 組裝 DraftReport（Pydantic 驗證）
    generated_at = to_iso8601(now_taipei())
    retry_count = int(state.get("retry_count") or 0)
    draft_raw = {
        "title":        _build_report_title(run_id),
        "body":         body,
        "sources":      sources,
        "generated_at": generated_at,
    }
    try:
        validated = DraftReportModel.model_validate(draft_raw)
        draft = validated.model_dump(exclude_none=True)
    except Exception as e:
        logger.error(f"[A5] DraftReport 驗證失敗：{e}，draft_report = None")
        return {"draft_report": None}

    # B4: 加入 model_version + generation_version_id（Pydantic 驗證後再注入，
    # 避免 model 的 strict schema 排除未知欄位；DraftReport TypedDict 為 total=False）
    draft["model_version"] = settings.OLLAMA_MODEL
    draft["generation_version_id"] = _build_generation_version_id(
        run_id, retry_count, body, generated_at
    )

    # DEVLOG-051: 開場白來源旗標——"fallback"（LLM 掛/額度用盡退官話）時前端顯示降級提示；
    # "no_events"（無災情事件）與 "llm"（潤飾成功）為正常路徑，不提示。
    draft["opening_source"] = opening_source
    # Preserve complete chapter-2 inputs before introducing AI organization.
    # Metadata only: never change approved report text or infer facts here.
    draft["action_evidence"] = action_evidence
    draft["action_organization"] = action_organization

    # DEVLOG-002: 蓋上起草當下的上游證據指紋，供日後 STALE 偵測。
    upstream_hash = compute_evidence_fingerprint(raw_evidence)
    draft["upstream_evidence_hash"] = upstream_hash

    logger.info(
        f"[A5] 草稿生成完成：title={draft['title']!r}，"
        f"引用來源 {len(sources)} 筆，model={draft['model_version']}，"
        f"gen_id={draft['generation_version_id']}，run_id={run_id}"
    )

    # 起草當下草稿必然反映最新上游 → VERIFIED 快照（供 KPI/稽核初始值）。
    # 注意：僅在真有 E004（_slow_errors 非空）時才加 active_errors 鍵，正常路徑
    # 維持「不觸碰 active_errors」的舊行為（避免空清單覆寫上游既有錯誤）。
    _new_errors = _slow_errors + narrative_errors
    return {
        "draft_report": draft,
        "report_sources": report_sources,
        # 階段 5：數值來源追溯交給下游 value_source_gate 判定，A5 只負責記錄。
        "value_trace": value_trace,
        "draft_verification": {
            "status": VERIFIED,
            "upstream_evidence_hash": upstream_hash,
            "current_evidence_hash": upstream_hash,
            "evaluated_at": generated_at,
        },
        **({"active_errors": _new_errors} if _new_errors else {}),
    }


# ── 輔助函式 ────────────────────────────────────────────────────

# 開場白事件上限：事件過多時只取前 N 筆餵 LLM 寫導言（避免 prompt 過長）。
_OPENING_MAX_EVENTS = 10

# 開場白排序：通報性質的「交通運輸」「重要即時訊息」往後排，讓實際災情案件
# （案件管制：土石流/積淹水/人命傷亡…，category 為各自災情類別字串）優先保留，
# 避免事件 >N 時 [:N] 切尾把排最後的重災情漏掉（僅影響開場白導言，報告本體不受影響）。
# 背景：記憶 project_a5_opening_top10_truncation；台帳 docs/report_diff/LEDGER.md(ROUTING)。
_OPENING_DEPRIORITIZED_KEYWORDS = ("交通", "重要即時訊息")


def _opening_event_priority(category: str) -> int:
    """開場白事件排序鍵：數字越小越優先（越不會被截尾）。

    通報性質（交通運輸/重要即時訊息）回 1 往後排；其餘實際災情案件回 0 最優先。
    搭配 Python 穩定排序，同級內保留 raw_evidence 原順序。
    """
    cat = (category or "").strip()
    for kw in _OPENING_DEPRIORITIZED_KEYWORDS:
        if kw in cat:
            return 1
    return 0


def _generate_narrative(
    raw_evidence: list, event_hint: Optional[str] = None,
) -> tuple:
    """best-effort 呼叫 LLM 產生「壹、災情簡要」開場白。

    回傳 (narrative_or_None, opening_source)，opening_source 三值（DEVLOG-051）：
      - "llm"      → LLM 潤飾成功
      - "no_events" → 無災情事件可寫，官話為正常路徑（不算降級）
      - "fallback" → 有事件但 LLM 失敗（不可用/額度用盡），退官話＝降級（前端要提示）
    narrative 為 None 時 compose_markdown 會用 deterministic 官話。

    event_hint：可選事件名（如「山陀兒颱風」）。有給時加進 prompt，讓開場白寫出正確
    颱風名而非「第×號」；未給（live 預設）→ prompt 與原本完全相同。
    """
    disasters = [
        ev.get("content") or {} for ev in raw_evidence or []
        if (ev.get("source_type") == "Fire_Dept_Scraper") or ("category" in (ev.get("content") or {}))
    ]
    if not disasters:
        return None, "no_events"

    # 事件過多時，先按類別優先級穩定排序（案件管制重災情優先），再取前 N 筆，
    # 避免 [:N] 切尾把排最後的重災情漏掉（見記憶 project_a5_opening_top10_truncation）。
    ordered = sorted(disasters, key=lambda d: _opening_event_priority(d.get("category") or ""))

    lines = []
    for d in ordered[:_OPENING_MAX_EVENTS]:
        cat = (d.get("category") or "").strip()
        dept = (d.get("department") or "").strip()
        body = clean_evidence_codes((d.get("content") or "").strip())
        lines.append(f"- [{cat}] {dept}：{body}".strip())
    _intro = f"本次災害事件為「{event_hint}」，開場白請寫出此颱風名稱、勿寫「第×號」。\n" if event_hint else ""
    user_prompt = _intro + "災情看板事件如下，請寫出災情簡要開場白：\n" + "\n".join(lines)

    resp = fetch_with_retry(
        lambda: _call_ollama_raising(user_prompt),
        max_retries=settings.OLLAMA_MAX_RETRIES,
        wait_seconds=settings.OLLAMA_RETRY_WAIT,
    )
    if not resp:
        logger.info("[A5] 災情簡要敘述 LLM 不可用，改用 deterministic 官話。")
        return None, "fallback"
    return clean_evidence_codes(_to_traditional(resp)), "llm"


def _call_ollama_raising(user_prompt: str) -> str:
    """呼叫 LLM 產生開場白，失敗或回傳空值時拋例外（供 fetch_with_retry 觸發重試）。

    供應商由環境變數 LLM_PROVIDER 決定：
      - 'gemini'：走雲端 Google Gemini（key 取自 GEMINI_API_KEY，model 取 GEMINI_MODEL）。
      - 其餘（含未設，即 live 預設）：走本地 Ollama → 行為與原本完全相同（byte-identical）。
    """
    provider = os.getenv("LLM_PROVIDER", "ollama").lower()
    if provider == "gemini":
        result = call_gemini_chat(
            system_prompt=_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            model=os.getenv("GEMINI_MODEL", "gemini-flash-latest"),
        )
    else:
        result = call_ollama_chat(
            system_prompt=_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            model=settings.OLLAMA_MODEL,
            base_url=settings.OLLAMA_BASE_URL,
            timeout=settings.OLLAMA_TIMEOUT,
        )
    if not result:
        raise RuntimeError(f"LLM({provider}) 回傳空值")
    return result


_OPENCC_CONVERTER = None  # 延遲初始化，避免每次評分重建


def _to_traditional(text: str) -> str:
    """用 OpenCC 把簡體字轉成繁體（台灣用字 s2twp）。

    本地開源模型偶爾混入簡體字，政府公文需繁體 → 一律後處理轉換。
    對已是繁體的文字為冪等（不變）。OpenCC 未安裝時原樣回傳（不阻斷流程）。
    """
    global _OPENCC_CONVERTER
    if not text:
        return text
    try:
        if _OPENCC_CONVERTER is None:
            import opencc
            _OPENCC_CONVERTER = opencc.OpenCC("s2twp")
        return _OPENCC_CONVERTER.convert(text)
    except Exception as e:  # opencc 未安裝 / 轉換失敗 → 不阻斷
        logger.warning(f"[A5] OpenCC 簡轉繁略過（{e}）")
        return text


def _sources_from_chunks(evidence_chunks: list) -> List[dict]:
    """從 evidence_chunks 組裝 sources 清單（供稽核/handoff，不渲染進正文）。

    每筆含 evidence_id / source_path / summary。正文已不含 [EVD-xxx]，故來源不再靠
    掃描正文取得，而是直接對應 A5 組裝所依據的全部 Evidence。
    """
    sources = []
    for c in evidence_chunks or []:
        eid = c.get("evidence_id")
        if not eid:
            continue
        citation = {
            "evidence_id": eid,
            "source_path": c.get("source_path", ""),
            "summary": c.get("content_summary", ""),
        }
        if c.get("source") is not None:
            citation["source"] = c["source"]
        sources.append(citation)
    return sources


def _merge_report_sources(*groups: list) -> list[dict]:
    """合併 Evidence 與結構化欄位來源，按九欄內容穩定去重。"""
    merged: list[dict] = []
    seen: set[tuple] = set()
    for group in groups:
        for candidate in group or []:
            source = SourceDescriptor.from_dict(candidate)
            if source is None:
                continue
            data = source.to_dict()
            key = tuple(sorted(data.items()))
            if key not in seen:
                seen.add(key)
                merged.append(data)
    return merged


def _append_structured_source_citations(
    citations: list[dict], report_sources: list[dict]
) -> list[dict]:
    """讓 dashboard A6 也看得到未經 evidence_chunks 的看板／EMIC 結構化來源。"""
    out = list(citations or [])
    existing = {
        tuple(sorted((citation.get("source") or {}).items()))
        for citation in out
        if isinstance(citation, dict) and isinstance(citation.get("source"), dict)
    }
    for source in report_sources or []:
        key = tuple(sorted(source.items()))
        if key in existing:
            continue
        existing.add(key)
        out.append({
            "evidence_id": f"SRC-{len(out) + 1:03d}",
            "source_path": source.get("source_locator", ""),
            "summary": f"{source.get('source_system', '')}：{source.get('source_field', '')}",
            "source": source,
        })
    return out


def _build_report_title(run_id: str) -> str:
    """
    從 run_id 生成報告標題。
    格式：臺東縣災害應變中心處置報告內容(第N報-HH時)
    Phase 1：N 固定為 1，HH 取 run_id 中的小時部分。
    """
    hour = "??時"
    if run_id and len(run_id) >= 14:
        # RUN-YYYYMMDDHHMMSS-XXXXXX → 取 HH
        try:
            hour_str = run_id[12:14]   # RUN-20260325[09]0000-...
            hour = f"{int(hour_str):02d}時"
        except (ValueError, IndexError):
            pass

    return f"臺東縣災害應變中心處置報告內容(第1報-{hour})"
