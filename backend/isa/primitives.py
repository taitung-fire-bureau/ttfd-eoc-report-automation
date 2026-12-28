"""
ISA 原子積木庫（Instruction Set Architecture）
依據：docs/technical/AI x BDD 規格驅動全自動開發術.md 第三章

原則：每個函式只做一件事，可在任何 Agent 中組合使用。
"""

import logging
import uuid
from datetime import datetime
from typing import Any, Optional

from backend.config import settings
from backend.models.source_types import VALID_SOURCE_TYPES
from backend.utils.hash_utils import (  # noqa: F401
    compute_sha256,
    verify_sha256,
)

# audit §3.9：時間 / hash 工具已搬到 backend.utils，這裡 re-export 維持向後相容
from backend.utils.time_utils import (  # noqa: F401
    TZ_TAIPEI,
    compute_data_lag_minutes,
    now_taipei,
    parse_iso8601,
    to_iso8601,
)

logger = logging.getLogger(__name__)

_SOURCE_CODE_MAP = dict(zip(VALID_SOURCE_TYPES, ("CWA", "FIRE", "DIFF"), strict=True))


# ── 識別碼生成 ──────────────────────────────────────────────

def generate_evidence_id(
    source_type: str,
    index: int = 1,
    date: Optional[Any] = None,
) -> str:
    """
    生成 Evidence ID
    格式：EVD-YYYYMMDD-SOURCE-NNN
    範例：EVD-20260326-CWA-001

    Args:
        source_type: "CWA_API" | "Fire_Dept_Scraper" | "Diff_Log"
        index:       序號（1-based）
        date:        指定日期（datetime），None 時使用 now_taipei()。
                     傳入 collection_time 可避免跨日採集時 ID 日期不一致。
    """
    date_str = (date or now_taipei()).strftime("%Y%m%d")
    source_code = _SOURCE_CODE_MAP.get(source_type, "UNK")
    return f"EVD-{date_str}-{source_code}-{index:03d}"


def generate_run_id() -> str:
    """生成本次執行的唯一 ID"""
    return f"RUN-{now_taipei().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"


# 雜湊與存證已搬到 backend.utils.hash_utils，上方已 re-export

# ── API 呼叫 ────────────────────────────────────────────────

def fetch_with_retry(
    fetch_fn,
    max_retries: int = 3,
    wait_seconds: int = 5,
    error_code: str = "E001"
) -> Optional[Any]:
    """
    帶重試機制的 API 呼叫
    失敗超過 max_retries 次 → 回傳 None（呼叫方負責觸發異常）
    """
    import time
    for attempt in range(1, max_retries + 1):
        try:
            result = fetch_fn()
            logger.info(f"[ISA] fetch 成功（第 {attempt} 次）")
            return result
        except Exception as e:
            logger.warning(f"[ISA] fetch 失敗（第 {attempt}/{max_retries} 次）：{e}")
            if attempt < max_retries:
                time.sleep(wait_seconds)
    logger.error(f"[ISA] {error_code}：連續 {max_retries} 次失敗，回傳 None")
    return None


# ── 異常建立 ────────────────────────────────────────────────

# 4 大類異常分類
# 詳見 docs/technical/anomaly_taxonomy.md
ERROR_CLASS_MAP: dict[str, str] = {
    "E001": "A",   # A 來源：資料來源連線失敗
    "E002": "A",   # A 來源：欄位格式錯誤 / 網頁結構改變
    "E003": "B",   # B 資料：時間排序異常（obs > col）
    "E004": "C",   # C 流程：Agent 推論逾時
    "E005": "B",   # B 資料：物理極限違反 / Sliding Window 斜率異常
    "E006": "D",   # D 輸出：規則庫違規（禁用詞 / STT 錯字）
    "E007": "A",   # A 來源：B2 schema drift（CWA / TTFD JSON 結構變動）
    "E008": "B",   # B 資料：雙來源數值不一致（結構表 vs 承辦自由文字，source_conflict）
    "E009": "B",   # B 資料：跨報累計欄位倒退（X1，cross_report_checks）
    "E010": "B",   # B 資料：跨報觀測時間倒流（X2，cross_report_checks）
    "E011": "A",   # A 來源：主來源與所有備援皆不可用（source_degradation，DEVLOG-058）
    "E012": "A",   # A 來源：主來源失敗、已自動切換備援（source_fallback，DEVLOG-059）
    "E013": "B",   # B 資料：邏輯自洽違規（負值／超範圍／合計≠分項／關鍵欄位缺漏，logic_checks，DEVLOG-060）
    "E014": "D",   # D 輸出：已知範本／單位用語錯誤（R-TEMPLATE-TYPO，logic_checks，DEVLOG-060）
    "E015": "C",   # C 流程：AI 品質提示不可用（judge LLM 全掛，ai_quality，DEVLOG-060）
    "E016": "B",   # B 資料：草稿業務數值對不到來源（value_provenance，DEVLOG-061）
    "E017": "D",   # D 輸出：AI 開場白複述無來源數字（已退回程式版開場白，DEVLOG-061）
}


def create_error(
    code: str,
    severity: str,
    description: str,
    class_: Optional[str] = None,
) -> dict:
    """
    建立 ActiveError 結構
    code: "E001"~"E017"
    severity: "P1"~"P4"
    class_: 可選；若 None 則依 ERROR_CLASS_MAP 自動推導。未知 code 預設為 "C"（流程兜底）
    """
    resolved_class = class_ if class_ is not None else ERROR_CLASS_MAP.get(code, "C")
    return {
        "code": code,
        "severity": severity,
        "class_": resolved_class,
        "triggered_at": to_iso8601(now_taipei()),
        "description": description,
        "resolved": False,
    }


def is_agent_inference_timeout(elapsed_sec: float) -> bool:
    """推論耗時是否達 E004 閾值（settings.AGENT_TIMEOUT_SEC，預設 60 秒）。"""
    return elapsed_sec >= settings.AGENT_TIMEOUT_SEC


def build_agent_timeout_error(agent: str, elapsed_sec: float) -> dict:
    """
    建立 E004（C 類流程異常 / P3 標記繼續）ActiveError。

    用於 A5 / Agent B：本地 LLM 推論「成功但耗時超過 AGENT_TIMEOUT_SEC」時，
    標記一筆 E004 進 active_errors（P3：不阻擋流程、報告章節加警語），
    讓「Agent 推論逾時」這個已定義的異常碼真正有 emitter（呼應 anomaly_taxonomy §3 E004）。
    """
    return create_error(
        code="E004",
        severity="P3",
        description=(
            f"{agent} 推論逾時：耗時 {elapsed_sec:.1f}s ≥ "
            f"{settings.AGENT_TIMEOUT_SEC:.0f}s 閾值（標記繼續，不阻擋流程）"
        ),
    )


# ── 資料驗證 ────────────────────────────────────────────────

def check_rainfall_physical_limit(
    rainfall_10min: float,
    limit: float = 300.0
) -> bool:
    """E005 檢查：10 分鐘雨量是否超過物理極限"""
    return rainfall_10min > limit


def check_time_order(obs_time: datetime, col_time: datetime) -> bool:
    """E003 檢查：observation_time 是否晚於 collection_time"""
    return obs_time > col_time


# ── LangGraph 輔助 ──────────────────────────────────────────

def should_trigger_hard_gate(active_errors: list) -> bool:
    """判斷是否需要觸發 Hard Gate"""
    return any(
        err["severity"] in ("P1", "P2") and not err["resolved"]
        for err in active_errors
    )


def should_enter_human_review(retry_count: int, max_retries: int = 3) -> bool:
    """Agent B 重試次數達上限 → 進入人工介入"""
    return retry_count >= max_retries


# ── LLM 呼叫（Ollama）────────────────────────────────────────

def call_ollama_chat(
    system_prompt: str,
    user_prompt: str,
    model: str = "llama3.2",
    base_url: str = "http://localhost:11434",
    timeout: float = 120.0,
    keep_alive: Optional[str] = None,
    response_format: Optional[str] = None,
    context_window: Optional[int] = None,
    thinking: Optional[bool] = None,
    temperature: Optional[float] = None,
    max_tokens: Optional[int] = None,
    seed: Optional[int] = None,
    reject_truncated: bool = False,
) -> Optional[str]:
    """
    呼叫本地 Ollama Chat API（/api/chat）
    回傳 LLM 回應文字，失敗時回傳 None。

    Args:
        system_prompt: 系統角色設定（報告格式規則）
        user_prompt:   使用者提問（含資料與指示）
        model:         Ollama 模型名稱（預設 llama3.2）
        base_url:      Ollama 服務位址
        timeout:       HTTP 逾時秒數
        keep_alive:    Ollama 模型常駐時長；None 時不帶入 payload
    """
    import requests
    url = f"{base_url}/api/chat"
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "stream": False,
    }
    if keep_alive is not None:
        payload["keep_alive"] = keep_alive
    if response_format is not None:
        payload["format"] = response_format
    options = {key: value for key, value in {
        "num_ctx": context_window, "temperature": temperature,
        "num_predict": max_tokens, "seed": seed,
    }.items() if value is not None}
    if options:
        payload["options"] = options
    if thinking is not None:
        payload["think"] = thinking
    try:
        resp = requests.post(url, json=payload, timeout=timeout)
        resp.raise_for_status()
        body = resp.json()
        if reject_truncated and body.get("done_reason") == "length":
            return None
        return body["message"]["content"]
    except Exception as e:
        logger.error(f"[ISA] Ollama 呼叫失敗：{e}")
        return None


# ── LLM 呼叫（Google Gemini，雲端）──────────────────────────────

def _gemini_extract_text(body: dict) -> Optional[str]:
    """從 generateContent 回應組裝文字。

    取 candidates[0].content.parts[] 內所有含 text 的片段串接（跳過 thoughtSignature
    等 thinking 欄位）。被安全機制擋下（無 candidates / 空 parts）回 None。
    """
    candidates = (body or {}).get("candidates") or []
    if not candidates:
        logger.warning(f"[ISA] Gemini 無 candidates（可能被 blockReason 擋）：{str(body)[:200]}")
        return None
    parts = ((candidates[0].get("content") or {}).get("parts")) or []
    texts = [
        p["text"] for p in parts
        if isinstance(p, dict) and isinstance(p.get("text"), str) and p["text"]
    ]
    joined = "".join(texts).strip()
    return joined or None


def _resolve_gemini_keys(api_key: Optional[str]) -> list:
    """彙整可用的 Gemini 金鑰；預設跨程序輪替每次請求的起點。

    傳入 api_key 時只用它；否則依序讀環境變數 GEMINI_API_KEY、GEMINI_API_KEY_2、
    GEMINI_API_KEY_3，過濾空字串與重複，再依保存的輪替位置排序。
    同 Google Cloud 專案的金鑰仍共用配額，輪替不會增加專案額度。
    """
    import os

    if api_key:
        return [api_key]
    keys: list = []
    for name in ("GEMINI_API_KEY", "GEMINI_API_KEY_2", "GEMINI_API_KEY_3"):
        value = (os.environ.get(name) or "").strip()
        if value and value not in keys:
            keys.append(value)
    from backend.services.gemini_key_pool import rotate_keys

    return rotate_keys(keys)


def _gemini_try_one_key(
    key: str,
    system_prompt: str,
    user_prompt: str,
    model: str,
    timeout: float,
    max_retries: int,
    base_url: str,
) -> tuple:
    """用單一把金鑰呼叫 Gemini generateContent，內含 429/5xx 指數退避重試。

    回傳 (text_or_None, try_next_key)：
      - 成功               → (text, False)
      - 429 重試用完、金鑰無效／未授權／模型不可用 → (None, True)
      - 其他失敗或內容被擋 → (None, False)，呼叫端應停止
    """
    import json as _json
    import time
    import urllib.error
    import urllib.request

    url = f"{base_url}/models/{model}:generateContent"
    payload = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
    }
    data = _json.dumps(payload).encode("utf-8")

    backoff = 5.0
    for attempt in range(1, max_retries + 1):
        req = urllib.request.Request(
            url, data=data,
            headers={"Content-Type": "application/json", "x-goog-api-key": key},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = _json.loads(resp.read().decode("utf-8"))
            return _gemini_extract_text(body), False
        except urllib.error.HTTPError as e:
            retryable = e.code == 429 or 500 <= e.code < 600
            detail = ""
            try:
                detail = e.read().decode("utf-8").replace(key, "[REDACTED]")[:300]
            except Exception:
                pass
            if retryable and attempt < max_retries:
                ra = e.headers.get("Retry-After") if e.headers else None
                try:
                    wait = float(ra) if ra else backoff
                except (TypeError, ValueError):
                    wait = backoff
                # Retry-After 夾上限：配額日重置時 Google 可能回數千秒，照睡會掛死整條 pipeline
                wait = min(wait, 60.0)
                logger.warning(
                    f"[ISA] Gemini {e.code} 退避重試（第 {attempt}/{max_retries} 次，"
                    f"等 {wait:.0f}s）：{detail}"
                )
                time.sleep(wait)
                backoff = min(backoff * 2, 60.0)
                continue
            logger.error(f"[ISA] Gemini HTTP {e.code} 失敗：{detail}")
            invalid_key = e.code == 400 and any(
                marker in detail for marker in ("API_KEY_INVALID", "API key not valid")
            )
            return None, e.code in (401, 403, 404, 429) or invalid_key
        except Exception as e:  # noqa: BLE001
            if attempt < max_retries:
                logger.warning(
                    f"[ISA] Gemini 呼叫例外退避重試（第 {attempt}/{max_retries} 次）：{type(e).__name__}"
                )
                time.sleep(backoff)
                backoff = min(backoff * 2, 60.0)
                continue
            logger.error(f"[ISA] Gemini 呼叫失敗：{type(e).__name__}")
            return None, False
    return None, False


def call_gemini_chat(
    system_prompt: str,
    user_prompt: str,
    model: str = "gemini-flash-latest",
    api_key: Optional[str] = None,
    timeout: float = 120.0,
    max_retries: int = 5,
    base_url: str = "https://generativelanguage.googleapis.com/v1beta",
) -> Optional[str]:
    """呼叫 Google Gemini generateContent REST API（urllib，零外部相依）。

    認證走 x-goog-api-key header。配額按 Google Cloud 專案與模型計，
    撞 429 時做指數退避重試；5xx 暫時性錯誤亦重試。

    未指定 api_key 時，三把金鑰每次輪替起點（1→2→3→1），位置跨產報程序保存。
    429 重試用完或金鑰／模型授權失敗時嘗試下一把；5xx 重試原金鑰，
    安全機制擋下內容時不換金鑰。單次請求最多走完一輪金鑰。

    Args:
        system_prompt: 系統角色設定（報告格式規則）
        user_prompt:   使用者提問（含資料與指示）
        model:         Gemini 模型名稱（預設 gemini-flash-latest）
        api_key:       金鑰；None 時依序讀 GEMINI_API_KEY[_2/_3]（不落任何檔案）
        timeout:       單次 HTTP 逾時秒數
        max_retries:   每把金鑰各自的 429 / 5xx 最大重試次數
        base_url:      API base
    """
    keys = _resolve_gemini_keys(api_key)
    if not keys:
        logger.error("[ISA] Gemini 呼叫失敗：缺 GEMINI_API_KEY")
        return None

    for idx, key in enumerate(keys, 1):
        text, try_next_key = _gemini_try_one_key(
            key, system_prompt, user_prompt, model, timeout, max_retries, base_url,
        )
        if text is not None:
            return text
        if try_next_key and idx < len(keys):
            logger.warning(
                f"[ISA] Gemini 本輪第 {idx} 個候選無法使用，改試下一把金鑰"
            )
            continue
        break
    return None
