import os

import pytest
from backend.config import settings
from backend.services.report_model import apply_report_model

DRAFTING_KEYS = ['LLM_PROVIDER', 'CHAPTER_REVIEW_LLM_PROVIDER', 'OLLAMA_MODEL', 'CHAPTER_REVIEW_MODEL']


@pytest.mark.parametrize('model', ['gemma3:4b', 'gemma4:12b'])
def test_selected_model_applies_to_drafting_stages_only(monkeypatch, model):
    monkeypatch.setattr(settings, 'OLLAMA_MODEL', 'original')
    for key in DRAFTING_KEYS:
        monkeypatch.setenv(key, 'original')
    monkeypatch.setenv('AGENT_B_LLM_PROVIDER', 'judge-provider')
    monkeypatch.setenv('AGENT_B_OLLAMA_MODEL', 'judge-model')
    apply_report_model(model)
    assert settings.OLLAMA_MODEL == model
    for key in DRAFTING_KEYS:
        assert os.environ[key] == ('ollama' if key.endswith('PROVIDER') else model)
    # The judge is the ruler: changing the writer must not change it.
    assert os.environ['AGENT_B_LLM_PROVIDER'] == 'judge-provider'
    assert os.environ['AGENT_B_OLLAMA_MODEL'] == 'judge-model'


def test_unset_judge_is_pinned_to_the_pre_selection_model(monkeypatch):
    # Agent B falls back to settings.OLLAMA_MODEL; without pinning, the judge
    # would silently follow the drafter.
    monkeypatch.setattr(settings, 'OLLAMA_MODEL', 'original')
    monkeypatch.delenv('AGENT_B_OLLAMA_MODEL', raising=False)
    for key in DRAFTING_KEYS:
        monkeypatch.setenv(key, 'original')
    apply_report_model('gemma3:4b')
    assert settings.OLLAMA_MODEL == 'gemma3:4b'
    assert os.environ['AGENT_B_OLLAMA_MODEL'] == 'original'


def test_empty_preserves_settings_and_unknown_is_rejected(monkeypatch):
    monkeypatch.setattr(settings, 'OLLAMA_MODEL', 'original')
    apply_report_model(None)
    assert settings.OLLAMA_MODEL == 'original'
    with pytest.raises(ValueError):
        apply_report_model('unknown')
    assert settings.OLLAMA_MODEL == 'original'
