import json
import pytest
from backend.services.chapter_review import review_chapters


@pytest.fixture(autouse=True)
def isolated_chapter_settings(monkeypatch):
    monkeypatch.delenv('CHAPTER_REVIEW_LLM_PROVIDER', raising=False)
    monkeypatch.delenv('CHAPTER_REVIEW_MODEL', raising=False)

BODY = '# 報告\n## 甲章\n鏟裝車20台\n## 乙章\n待命中\n'


def proposal():
    return {'chapters':[{'id':'C1','score':0.8,'findings':[{'line':3,'reason':'段落可更清楚','suggestion':'依用途分段，不新增數字'}]},
                        {'id':'C2','score':0.95,'findings':[]}]}


def test_complete_located_advisory():
    def call(system,prompt):
        assert '鏟裝車20台' in prompt and '待命中' in prompt
        return json.dumps(proposal(),ensure_ascii=False)
    result=review_chapters(BODY,caller=call)
    assert result['status']=='completed' and result['advisory_only']
    finding=result['chapters'][0]['findings'][0]
    assert BODY[finding['start']:finding['end']]==finding['quote']
    assert finding['line']==3


@pytest.mark.parametrize('change',['missing','duplicate','invented_quote','other_chapter','bad_score','low_without_reason','extra','json'])
def test_invalid_model_content_is_not_adopted(change):
    p=proposal()
    if change=='missing': p['chapters'].pop()
    if change=='duplicate': p['chapters'][1]['id']='C1'
    if change=='invented_quote': p['chapters'][0]['findings'][0]['line']=9999
    if change=='other_chapter': p['chapters'][0]['findings'][0]['line']=5
    if change=='bad_score': p['chapters'][0]['score']=True
    if change=='low_without_reason': p['chapters'][0]['findings']=[]
    if change=='extra': p['chapters'][0]['rewrite']='新增內容'
    result=review_chapters(BODY,caller=lambda *_:'bad json' if change=='json' else json.dumps(p))
    assert result['status']=='unavailable' and not result['chapters']


def test_capacity_and_failure_do_not_claim_reviewed():
    def never(*_): raise AssertionError('should not call')
    assert review_chapters('## 大章\n'+'字'*60000,caller=never)['status']=='unavailable'
    assert review_chapters('沒有章節',caller=never)['status']=='unavailable'
    def fail(*_): raise RuntimeError('secret-key')
    result=review_chapters(BODY,caller=fail)
    assert 'secret-key' not in json.dumps(result)


def test_gemma_configuration_is_independent_of_other_agents(monkeypatch):
    from backend.services import chapter_review as module
    monkeypatch.setenv('AGENT_B_LLM_PROVIDER', 'gemini')
    monkeypatch.setenv('LLM_PROVIDER', 'gemini')
    monkeypatch.setenv('GEMINI_MODEL', 'other-cloud-model')
    monkeypatch.setattr(module.settings, 'OLLAMA_MODEL', 'other-local-model')
    captured = {}
    def call(system, prompt, **kwargs):
        captured.update(kwargs)
        return json.dumps(proposal())
    monkeypatch.setattr(module, 'call_ollama_chat', call)
    result = review_chapters(BODY)
    assert result['status'] == 'completed'
    assert result['version'] == 'chapter-clarity-v2'
    assert result['provider'] == 'ollama' and result['model'] == 'gemma4:12b'
    assert captured['model'] == 'gemma4:12b'
    assert captured['context_window'] == 32768 and captured['thinking'] is False
    assert captured['temperature'] == 0.2 and captured['max_tokens'] == 4096
    assert captured['seed'] == 101 and captured['reject_truncated'] is True
    assert captured['keep_alive'] == '0'
    assert result['execution_config']['context_window'] == 32768
    assert module.settings.OLLAMA_MODEL == 'other-local-model'


def test_explicit_chapter_model_override(monkeypatch):
    from backend.services import chapter_review as module
    monkeypatch.setenv('CHAPTER_REVIEW_MODEL', 'test-chapter-model')
    def call(*args, **kwargs):
        assert kwargs['model'] == 'test-chapter-model'
        return json.dumps(proposal())
    monkeypatch.setattr(module, 'call_ollama_chat', call)
    assert review_chapters(BODY)['model'] == 'test-chapter-model'


def test_gemini_chapters_use_shared_key_pool_and_configured_model(monkeypatch):
    from backend.services import chapter_review as module
    monkeypatch.setenv('CHAPTER_REVIEW_LLM_PROVIDER', 'gemini')
    monkeypatch.setenv('GEMINI_MODEL', 'gemini-3.6-flash')
    monkeypatch.delenv('GEMINI_API_KEY', raising=False)
    monkeypatch.setenv('GEMINI_API_KEY_2', 'fake-secondary')
    def call(*args, **kwargs):
        assert 'api_key' not in kwargs
        assert kwargs['model'] == 'gemini-3.6-flash'
        return json.dumps(proposal())
    monkeypatch.setattr(module, 'call_gemini_chat', call)
    assert review_chapters(BODY)['status'] == 'completed'


def test_failed_chapter_call_does_not_fall_back_or_claim_pass(monkeypatch):
    from backend.services import chapter_review as module
    monkeypatch.setattr(module, 'call_ollama_chat', lambda *args, **kwargs: None)
    def forbidden(*args, **kwargs):
        pytest.fail('No silent provider fallback')
    monkeypatch.setattr(module, 'call_gemini_chat', forbidden)
    result = review_chapters(BODY)
    assert result['status'] == 'unavailable' and result['chapters'] == []
    monkeypatch.setenv('CHAPTER_REVIEW_LLM_PROVIDER', 'unsupported')
    monkeypatch.setattr(module, 'call_ollama_chat', forbidden)
    assert review_chapters(BODY)['status'] == 'unavailable'


def test_production_prompt_matches_evaluated_candidate():
    from pathlib import Path
    from backend.services.chapter_review import SYSTEM
    candidate = Path(__file__).parents[1] / 'golden/chapter_clarity_gemma_candidate.txt'
    assert SYSTEM == candidate.read_text(encoding='utf-8')
