import pytest
from backend.services.qa import auto_collection as auto

@pytest.mark.parametrize('q,expected', [('Agent B', 'eoc'), ('品質評分','eoc'), ('EMIC 登入','emic'), ('EOC 登入','eoc'), ('EMIC 和 EOC 登入差別','ambiguous')])
def test_explicit_routing(q, expected):
    assert auto.explicit_scope(q) == expected


# Chinese text touching the system name is how people actually type; \b never
# matched these because Python counts CJK characters as word characters.
@pytest.mark.parametrize('q,expected', [
    ('EMIC如何登入？', 'emic'),
    ('EOC怎麼登入', 'eoc'),
    ('在EMIC裡怎麼通報', 'emic'),
    ('emic怎麼下載', 'emic'),
    ('EMIC2.0怎麼登入', 'emic'),
    ('A5草稿怎麼改', 'eoc'),
    ('在A3看到警告', 'eoc'),
    ('EMIC跟EOC差在哪', 'ambiguous'),
    ('ACADEMIC 教材', None),
    ('A12 表格', None),
])
def test_explicit_routing_with_adjacent_chinese(q, expected):
    assert auto.explicit_scope(q) == expected


def _broken_eoc():
    raise FileNotFoundError('qa_eoc_integrated.json')


def test_missing_eoc_kb_still_answers_emic(monkeypatch):
    emic = dict(chunks=[{'text': 'EMIC ONLY'}], source_file_hash='a'*64)
    monkeypatch.setattr(auto, 'load_eoc', _broken_eoc)
    monkeypatch.setattr(auto, 'vectors_match_runtime', lambda p: True)
    def answer(q, chunks, **kwargs):
        assert chunks == emic['chunks']
        return dict(ok=True, matched=True, answer='說明', sources=[dict(slide=3)])
    monkeypatch.setattr(auto, 'answer_question', answer)
    result = auto.answer_auto('EMIC如何登入？', emic_payload=emic)
    assert result['collection'] == 'emic'
    assert result['answer'].startswith('【EMIC')


def test_missing_eoc_kb_says_so_for_eoc_questions(monkeypatch):
    emic = dict(chunks=[{'text': 'EMIC ONLY'}], source_file_hash='a'*64)
    monkeypatch.setattr(auto, 'load_eoc', _broken_eoc)
    monkeypatch.setattr(auto, 'vectors_match_runtime', lambda p: True)
    monkeypatch.setattr(auto, 'answer_question', lambda *a, **k: pytest.fail('must not answer from EMIC'))
    result = auto.answer_auto('Agent B 分數怎麼看', emic_payload=emic)
    assert result['matched'] is False
    assert result['answer'] == auto.EOC_UNAVAILABLE_ANSWER

def test_unclear_login_asks_before_generation(monkeypatch):
    monkeypatch.setattr(auto, 'hybrid_retrieve', lambda *a, **k: [dict(score=.9)])
    monkeypatch.setattr(auto, 'is_confident_hit', lambda h: True)
    assert auto.choose_scope('如何登入？', {'emic':{'chunks':[]}, 'eoc':{'chunks':[]}}) == 'ambiguous'

def test_no_source_never_defaults_to_emic(monkeypatch):
    monkeypatch.setattr(auto, 'hybrid_retrieve', lambda *a, **k: [])
    assert auto.choose_scope('不存在的功能', {'emic':{'chunks':[]}, 'eoc':{'chunks':[]}}) is None

def test_only_selected_corpus_reaches_answerer(monkeypatch):
    emic = dict(chunks=[{'text':'EMIC ONLY'}], source_file_hash='a'*64)
    eoc = dict(chunks=[{'text':'EOC ONLY'}], source_file_hash='b'*64)
    monkeypatch.setattr(auto, 'load_eoc', lambda: eoc)
    monkeypatch.setattr(auto, 'vectors_match_runtime', lambda p: True)
    def answer(q, chunks, **kwargs):
        assert chunks == eoc['chunks']
        return dict(ok=True, matched=True, answer='說明', sources=[dict(slide=16)])
    monkeypatch.setattr(auto, 'answer_question', answer)
    result = auto.answer_auto('Agent B', emic_payload=emic)
    assert result['collection'] == 'eoc'
    assert result['sources'][0]['source_version'] == 'b'*64
    assert result['answer'].startswith('【EOC')


# 審查第 12 項（2026-11-14）：自動分流選到 EOC 時，必須與 /api/qa-eoc 用同一段
# 範圍提示與同一個 document_id，否則同一題從兩個入口問會得到不同的回答與出處。
def test_auto_eoc_uses_same_prompt_and_document_id_as_answer_eoc(monkeypatch):
    from backend.services.qa import eoc_collection
    emic = dict(chunks=[{'text':'EMIC ONLY'}], source_file_hash='a'*64)
    eoc = dict(chunks=[{'text':'EOC ONLY'}], source_file_hash='b'*64)
    monkeypatch.setattr(auto, 'load_eoc', lambda: eoc)
    monkeypatch.setattr(auto, 'vectors_match_runtime', lambda p: True)
    seen = {}
    def answer(q, chunks, *, llm_fn=None, **kwargs):
        llm_fn('SYS', 'USER')
        return dict(ok=True, matched=True, answer='說明', sources=[dict(slide=16)])
    monkeypatch.setattr(auto, 'answer_question', answer)
    def llm(system, user):
        seen['system'] = system
        return ''
    result = auto.answer_auto('Agent B 分數怎麼看', emic_payload=emic, llm_fn=llm)
    assert seen['system'] == 'SYS' + eoc_collection._EOC_SYSTEM_SUFFIX
    assert result['sources'][0]['document_id'] == eoc_collection.DOCUMENT_ID == 'eoc-operations'


# 審查第 13 項（2026-11-14）：分流時已檢索（含重排）過的結果要傳給 answer_question，
# 不可對選中的教材再算一次——每次 hybrid_retrieve 都含一次 cross-encoder 重排。
def test_inferred_route_reuses_retrieval_hits(monkeypatch):
    emic = dict(chunks=[{'text':'EMIC ONLY'}], source_file_hash='a'*64)
    eoc = dict(chunks=[{'text':'EOC ONLY'}], source_file_hash='b'*64)
    monkeypatch.setattr(auto, 'load_eoc', lambda: eoc)
    monkeypatch.setattr(auto, 'vectors_match_runtime', lambda p: True)
    calls = []
    emic_hits = [dict(score=.9, rerank_score=.9)]
    def retrieve(q, chunks, **kwargs):
        calls.append(chunks)
        return emic_hits if chunks is emic['chunks'] else []
    monkeypatch.setattr(auto, 'hybrid_retrieve', retrieve)
    monkeypatch.setattr(auto, 'is_confident_hit', lambda h: True)
    received = {}
    def answer(q, chunks, *, hits=None, **kwargs):
        received['hits'] = hits
        return dict(ok=True, matched=True, answer='說明', sources=[dict(slide=3)])
    monkeypatch.setattr(auto, 'answer_question', answer)
    result = auto.answer_auto('災情查報怎麼新增', emic_payload=emic)
    assert result['collection'] == 'emic'
    assert len(calls) == 2  # one per corpus for routing, none afterwards
    assert received['hits'] is emic_hits
    assert result['sources'][0]['document_id'] == 'emic'


def test_answer_question_with_precomputed_hits_skips_retrieval(monkeypatch):
    from backend.services.qa import answering
    monkeypatch.setattr(answering, 'hybrid_retrieve',
                        lambda *a, **k: pytest.fail('precomputed hits must not be recomputed'))
    result = answering.answer_question('任意問題', [{'text': 'x'}], hits=[])
    assert result['matched'] is False
