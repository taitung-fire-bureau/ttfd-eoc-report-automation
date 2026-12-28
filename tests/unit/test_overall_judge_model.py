from backend.agents import agent_b_scorer as scorer
import pytest


def test_judge_override_does_not_change_shared_model(monkeypatch):
    monkeypatch.setenv('AGENT_B_LLM_PROVIDER', 'ollama')
    monkeypatch.setenv('AGENT_B_OLLAMA_MODEL', 'gemma4:12b')
    monkeypatch.setattr(scorer.settings, 'OLLAMA_MODEL', 'gemma4:12b')
    calls = []
    def call(**kw):
        calls.append(kw)
        return '0.92'
    monkeypatch.setattr(scorer, 'call_ollama_chat', call)
    scorer._reset_judge_usage()
    assert scorer._llm_judge('test') == .92
    assert calls[0]['model'] == 'gemma4:12b'
    assert calls[0]['thinking'] is False
    assert calls[0]['temperature'] == 0
    assert calls[0]['reject_truncated'] is True
    # 4 back-to-back calls per round: keep the judge loaded between them.
    assert calls[0]['keep_alive'] == '5m'
    assert scorer.settings.OLLAMA_MODEL == 'gemma4:12b'
    assert scorer._judge_usage['model'] == 'gemma4:12b'
    assert scorer._judge_usage['calls'][0]['execution_config']['seed'] == 101


def test_blank_override_preserves_existing_selection(monkeypatch):
    monkeypatch.setenv('AGENT_B_LLM_PROVIDER', 'ollama')
    monkeypatch.setenv('AGENT_B_OLLAMA_MODEL', ' ')
    monkeypatch.setattr(scorer.settings, 'OLLAMA_MODEL', 'gemma4:12b')
    def call(**kw):
        assert kw['model'] == 'gemma4:12b'
        return None
    monkeypatch.setattr(scorer, 'call_ollama_chat', call)
    scorer._reset_judge_usage()
    assert scorer._llm_judge('test') is None
    assert scorer._judge_usage['calls'][0]['status'] == 'unavailable'


@pytest.mark.parametrize('text', ['0.9 because 1 item is wrong', '第1項不合格，0.3', '-0.2', '1.2', '0.9 0.8',
                                  '0.9\n理由：第1章數字有誤', '分數：0.9，但第2章有誤', '**0.9** 0.8', '1.2。'])
def test_explanations_or_invalid_values_are_not_mistaken_for_scores(text):
    assert scorer._parse_score(text) is None


@pytest.mark.parametrize('text,expected', [
    ('0.85', 0.85), ('0.85。', 0.85), ('0.85.', 0.85), ('**0.9**', 0.9), ('`0.7`', 0.7),
    ('分數：0.8', 0.8), ('Score: 1.0', 1.0), ('「0.6」', 0.6), ('  0  ', 0.0), ('1.', 1.0),
])
def test_lone_score_with_harmless_wrapping_is_accepted(text, expected):
    assert scorer._parse_score(text) == expected
