"""One question entry point; select a corpus before generation to avoid page collisions."""
import logging
import re
from backend.services.qa.answering import answer_question
from backend.services.qa import eoc_collection
from backend.services.qa.eoc_collection import load_eoc
from backend.services.qa.kb import load_kb_payload
from backend.services.qa.retrieval import hybrid_retrieve, is_confident_hit, vectors_match_runtime

_log = logging.getLogger(__name__)

# Not \b: Python's Unicode \w counts CJK characters as word characters, so
# r'\bEMIC\b' never matches '在EMIC裡' or 'EMIC如何登入'. Only ASCII letters
# count as "the same word" here. Digits may follow EMIC ('EMIC2.0' is the
# training's own name); A1–A6 must not be the prefix of A10/A12.
_EMIC_RE = re.compile(r'(?<![A-Za-z])EMIC(?![A-Za-z])', re.I)
_EOC_RE = re.compile(r'(?<![A-Za-z])EOC(?![A-Za-z])', re.I)
_EOC_TOPIC_RE = re.compile(
    r'Agent\s*B|品質評分|Format\s*Gate|Hard\s*Gate|本報次|修訂提案|跨報|產報|'
    r'(?<![A-Za-z0-9])A[1-6](?![0-9])', re.I)

EOC_UNAVAILABLE_ANSWER = ('EOC 系統操作手冊目前無法載入，暫時只能回答 EMIC 教育訓練的問題。'
                          '請通知系統管理員檢查 EOC 教材檔。')


def explicit_scope(question):
    emic = bool(_EMIC_RE.search(question))
    eoc = bool(_EOC_RE.search(question))
    if emic and eoc:
        return 'ambiguous'
    if emic or eoc:
        return 'emic' if emic else 'eoc'
    return 'eoc' if _EOC_TOPIC_RE.search(question) else None


def _route(question, corpora, encode_fn=None):
    """Return (scope, hits_by_corpus); hits are reused so no corpus is retrieved twice."""
    explicit = explicit_scope(question)
    if explicit:
        return explicit, {}
    hits = {key: hybrid_retrieve(question, p['chunks'], encode_fn=encode_fn) for key, p in corpora.items()}
    eligible = {key: values[0] for key, values in hits.items() if values and is_confident_hit(values[0])}
    if not eligible:
        return None, hits
    if len(eligible) == 1:
        return next(iter(eligible)), hits
    # Shared actions (login, accounts, downloads) require disambiguation when both
    # corpora qualify. A clearly separated ranking may select other operations.
    if re.search(r'登入|密碼|帳號|下載|登出', question):
        return 'ambiguous', hits
    field = 'rerank_score' if all('rerank_score' in h for h in eligible.values()) else 'score'
    ranked = sorted(eligible, key=lambda key: eligible[key].get(field, 0), reverse=True)
    if eligible[ranked[0]].get(field, 0) - eligible[ranked[1]].get(field, 0) < 0.15:
        return 'ambiguous', hits
    return ranked[0], hits


def choose_scope(question, corpora, encode_fn=None):
    return _route(question, corpora, encode_fn)[0]


def answer_auto(question, *, emic_payload=None, encode_fn=None, llm_fn=None):
    emic = emic_payload if emic_payload is not None else load_kb_payload()
    if not vectors_match_runtime(emic):
        emic = {**emic, 'chunks': [{k:v for k,v in c.items() if k != 'vector'} for c in emic['chunks']]}
    corpora = {'emic': emic}
    # A missing or invalid EOC manual must not take EMIC answers down with it:
    # docs/manuals is not in git, so a clean checkout or deploy package lacks it.
    try:
        corpora['eoc'] = load_eoc()
    except (OSError, ValueError) as exc:  # JSONDecodeError is a ValueError
        _log.error('[QA] EOC 教材載入失敗，本題只用 EMIC 教材：%s', exc)
    scope, routed_hits = _route(question, corpora, encode_fn)
    if scope == 'eoc' and 'eoc' not in corpora:
        return dict(ok=True, matched=False, degraded=False, sources=[], collection='auto',
                    answer=EOC_UNAVAILABLE_ANSWER)
    if scope == 'ambiguous':
        return dict(ok=True, matched=False, degraded=False, sources=[], collection='auto',
                    answer='兩套系統都有相關操作，請在問題中補充系統名稱，例如「EOC 如何登入？」或「EMIC 如何登入？」。不用切換視窗或選單。')
    if scope is None:
        return dict(ok=True, matched=False, degraded=False, sources=[], collection='auto',
                    answer='兩份教材中都沒有找到足夠依據。請補充功能名稱或畫面上的提示，我再幫你查。')
    payload = corpora[scope]
    # EOC answers must match /api/qa-eoc: same scope instruction, same document id.
    is_eoc = scope == 'eoc'
    result = answer_question(question, payload['chunks'], encode_fn=encode_fn,
                             llm_fn=eoc_collection.eoc_scoped_llm(llm_fn) if is_eoc else llm_fn,
                             hits=routed_hits.get(scope))
    label = eoc_collection.LABEL if is_eoc else 'EMIC 教育訓練'
    result.update(collection=scope, source_version=payload.get('source_file_hash'))
    for source in result.get('sources', []):
        source.update(collection=scope, document_title=label,
                      document_id=eoc_collection.DOCUMENT_ID if is_eoc else 'emic',
                      source_version=payload.get('source_file_hash'))
    if result.get('answer'):
        result['answer'] = f'【{label}】\n' + result['answer']
    return result
