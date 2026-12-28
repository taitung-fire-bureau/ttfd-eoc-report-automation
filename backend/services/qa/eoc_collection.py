"""EOC collection adapter: keep EMIC data and its calibrated retrieval untouched."""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

from backend.services.qa.answering import answer_question
from backend.services.qa.llm import call_llm
from backend.services.qa.retrieval import vectors_match_runtime
from backend.utils.safe_path import env_path

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_PATH = ROOT / 'docs/manuals/eoc-qa-20260921/完整版/qa_eoc_integrated.json'
LABEL = 'EOC 系統操作手冊'
# One id for this document regardless of entry point (/api/qa-eoc or /api/qa-auto).
DOCUMENT_ID = 'eoc-operations'
_EOC_SYSTEM_SUFFIX = '本次教材為 EOC 災害處置報告系統操作手冊，僅說明操作，不提供即時災情，也不代為執行操作。'


def eoc_scoped_llm(llm_fn=None):
    """Wrap the LLM so every EOC answer carries the same scope instruction."""
    def scoped_llm(system, user):
        return (llm_fn or call_llm)(system + _EOC_SYSTEM_SUFFIX, user)
    return scoped_llm


def kb_path():
    # Do not use QA_KB_PATH: that setting belongs to the existing EMIC service.
    # QA_EOC_KB_PATH 先過 safe_path 的字元白名單。
    return (env_path('QA_EOC_KB_PATH') or DEFAULT_PATH).resolve()


@lru_cache(maxsize=2)
def _load(path, mtime, size):
    payload = json.loads(Path(path).read_text(encoding='utf-8'))
    chunks = payload.get('chunks', [])
    if not chunks or not str(payload.get('source', '')).startswith('EOC'):
        raise ValueError('EOC 教材未就緒或來源不符')
    pages = [c.get('slide') for c in chunks]
    if any(type(p) is not int or p < 1 for p in pages) or len(set(pages)) != len(pages):
        raise ValueError('EOC 教材頁碼重複或無效')
    if not payload.get('source_file_hash'):
        raise ValueError('EOC 教材缺少版本指紋')
    if not vectors_match_runtime(payload):
        for c in chunks:
            c.pop('vector', None)
    return payload


def load_eoc():
    path = kb_path()
    stat = path.stat()
    return _load(str(path), stat.st_mtime_ns, stat.st_size)


def answer_eoc(question, *, encode_fn=None, llm_fn=None):
    payload = load_eoc()
    # Explicitly cross-system questions need a scope choice; never silently use EMIC.
    if re.search(r'EMIC', question, re.I):
        return dict(ok=True, matched=False, degraded=False, sources=[], collection='eoc',
                    answer='目前選擇 EOC 系統操作。EMIC 問題請切換教材；兩套系統的操作請分開詢問。')
    result = answer_question(question, payload['chunks'], encode_fn=encode_fn,
                             llm_fn=eoc_scoped_llm(llm_fn))
    result['collection'] = 'eoc'
    result['source_version'] = payload['source_file_hash']
    for source in result.get('sources', []):
        source.update(collection='eoc', document_title=LABEL,
                      document_id=DOCUMENT_ID, source_version=payload['source_file_hash'])
    if result.get('answer'):
        result['answer'] = f'【{LABEL}】\n' + result['answer']
    return result
