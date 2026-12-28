"""
Agent Rules Library loader and checkers.

Loads backend/config/agent_rules.yaml and exposes:
  - load_rules(): cached dict
  - check_forbidden_terms(text)
  - apply_stt_corrections(text)
  - validate_typhoon_name(name)
  - validate_township(name)
  - known_disaster_types()

Consumed by Format Gate, A3, Agent B coherence/語氣 dimension.
"""
from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path
from typing import List, Tuple

import yaml

logger = logging.getLogger(__name__)

_RULES_PATH = Path(__file__).resolve().parents[1] / "config" / "agent_rules.yaml"


@lru_cache(maxsize=1)
def load_rules() -> dict:
    if not _RULES_PATH.exists():
        logger.error("[rules_library] rules file missing: %s", _RULES_PATH)
        return {}
    with _RULES_PATH.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def rules_version() -> str:
    return str(load_rules().get("version", "unknown"))


# ── Forbidden terms ──────────────────────────────────────────────

# F1: 不同 context_type 對禁用詞 category 的豁免規則。
# 來源：lifecycle test 兩事件實測（山陀兒「大約」、杜蘇芮「一些」均為會議紀錄口語），
# 詳見 docs/backtest/2026_q3_lifecycle_test.md §4.1 + §9.2。
#
# meeting_minutes：會議紀錄逐字稿。口語化的量詞（quantifier）為合理使用，
# 但情緒誇飾（magnitude / judgment）與推測性用詞（speculation）仍應擋。
CONTEXT_EXEMPTIONS: dict[str, set[str]] = {
    "meeting_minutes": {"quantifier"},
}


def check_forbidden_terms(text: str, context_type: str | None = None) -> List[dict]:
    """Return list of hits with full 三欄結構.

    Each hit: {term, correct, trigger, reason, severity, category}.
    Returns empty list if text is empty or no matches.

    Args:
        text: 要檢查的文字
        context_type: 文字來源語境（None / "meeting_minutes" / 其他自訂）。
            None（預設）= 嚴格模式（適用於正式報告 draft、API 抓取 evidence）。
            "meeting_minutes" = 寬鬆模式（豁免 quantifier 類，符合會議口語慣例）。
    """
    if not text:
        return []
    exempt_categories = CONTEXT_EXEMPTIONS.get(context_type or "", set())
    hits = []
    for entry in load_rules().get("forbidden_terms", []) or []:
        term = entry.get("term")
        category = entry.get("category", "unspecified")
        if not term or term not in text:
            continue
        if category in exempt_categories:
            continue
        hits.append({
            "term": term,
            "correct": entry.get("correct", ""),
            "trigger": entry.get("trigger", ""),
            "reason": entry.get("reason", ""),
            "severity": entry.get("severity", "P2"),
            "category": category,
        })
    return hits


# ── STT corrections ──────────────────────────────────────────────

def apply_stt_corrections(text: str) -> Tuple[str, List[dict]]:
    """Replace known STT mis-hearings. Returns (corrected_text, applied_list)."""
    if not text:
        return text, []
    applied = []
    out = text
    for entry in load_rules().get("stt_corrections", []) or []:
        wrong = entry.get("wrong")
        correct = entry.get("correct")
        if wrong and correct and wrong in out:
            out = out.replace(wrong, correct)
            applied.append({
                "wrong": wrong,
                "correct": correct,
                "category": entry.get("category", ""),
            })
    return out, applied


# ── Whitelist checks ─────────────────────────────────────────────

def validate_typhoon_name(name: str) -> bool:
    return name in set(load_rules().get("typhoons", []) or [])


def validate_township(name: str) -> bool:
    return name in set(load_rules().get("townships", []) or [])


def known_disaster_types() -> List[str]:
    return list(load_rules().get("disaster_types", []) or [])


# ── Source consistency ──────────────────────────────────────────

def source_consistency_threshold(key: str, default: float = 0.0) -> float:
    cfg = load_rules().get("source_consistency", {}) or {}
    return float(cfg.get(key, default))
