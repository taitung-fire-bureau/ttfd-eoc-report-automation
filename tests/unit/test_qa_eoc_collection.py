import json
import pytest
from backend.services.qa import eoc_collection as eoc


@pytest.fixture
def kb(tmp_path, monkeypatch):
    path = tmp_path / 'eoc.json'
    payload = dict(source='EOC操作.pptx', source_file_hash='a'*64,
                   chunks=[dict(slide=1, title='EOC操作', text='保存提案', vector=[1])])
    path.write_text(json.dumps(payload), encoding='utf-8')
    monkeypatch.setenv('QA_EOC_KB_PATH', str(path))
    monkeypatch.setenv('QA_KB_PATH', str(tmp_path/'emic-must-not-be-read.json'))
    eoc._load.cache_clear()
    return path, payload


def test_eoc_load_is_independent_of_emic_env(kb):
    assert eoc.load_eoc()['chunks'][0]['text'] == '保存提案'


def test_duplicate_pages_rejected(kb):
    path, p = kb
    p['chunks'] *= 2
    path.write_text(json.dumps(p), encoding='utf-8')
    with pytest.raises(ValueError, match='頁碼'):
        eoc.load_eoc()


def test_wrong_document_rejected(kb):
    path, p = kb
    p['source'] = 'EMIC.pptx'
    path.write_text(json.dumps(p), encoding='utf-8')
    with pytest.raises(ValueError, match='來源'):
        eoc.load_eoc()


def test_cross_system_question_never_calls_model(kb, monkeypatch):
    monkeypatch.setattr(eoc, 'answer_question', lambda *a, **k: pytest.fail('must not retrieve'))
    r = eoc.answer_eoc('EMIC 如何核准？')
    assert not r['matched'] and not r['sources'] and '切換' in r['answer']


def test_answer_keeps_document_namespace_and_shared_guard(kb, monkeypatch):
    def answer(question, chunks, encode_fn, llm_fn):
        assert chunks[0]['text'] == '保存提案'
        assert llm_fn('system', 'user') == '保存提案'
        return dict(ok=True, matched=True, degraded=False, answer='保存提案（出處：第 1 頁）',
                    sources=[dict(slide=1, title='保存')])
    monkeypatch.setattr(eoc, 'answer_question', answer)
    def llm(system, user):
        assert 'EOC' in system and '不提供即時災情' in system
        return '保存提案'
    r = eoc.answer_eoc('怎麼保存？', llm_fn=llm)
    assert r['sources'][0]['document_id'] == 'eoc-operations'
    assert r['sources'][0]['source_version'] == 'a'*64
    assert r['answer'].startswith('【EOC 系統操作手冊】')


def test_missing_eoc_never_falls_back_to_emic(tmp_path, monkeypatch):
    monkeypatch.setenv('QA_EOC_KB_PATH', str(tmp_path/'missing.json'))
    with pytest.raises(FileNotFoundError):
        eoc.answer_eoc('怎麼產報？')
