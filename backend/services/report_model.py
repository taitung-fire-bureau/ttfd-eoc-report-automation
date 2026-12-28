"""Per-request drafting-model selection; pipeline runs in an isolated child process.

Only the writing side follows the selection: A5 drafting, chapter review and
revision validation (which reads settings.OLLAMA_MODEL). The Agent B judge does
not. Its thresholds (0.85) were calibrated on one judge model, and
agent_b_scorer deliberately ignores drafting-side settings so that the ruler is
never swapped together with the writer. Scores stay comparable across runs no
matter which drafting model a user picks.
"""
import os

SUPPORTED_REPORT_MODELS = ('gemma3:4b', 'gemma4:12b')


def apply_report_model(model):
    if not model:
        return
    if model not in SUPPORTED_REPORT_MODELS:
        raise ValueError('Unsupported report model')
    from backend.config import settings
    # Agent B falls back to settings.OLLAMA_MODEL when AGENT_B_OLLAMA_MODEL is
    # unset, so pin the current judge before moving the drafter.
    if not os.environ.get('AGENT_B_OLLAMA_MODEL', '').strip():
        os.environ['AGENT_B_OLLAMA_MODEL'] = settings.OLLAMA_MODEL
    settings.OLLAMA_MODEL = model
    for provider in ('LLM_PROVIDER', 'CHAPTER_REVIEW_LLM_PROVIDER'):
        os.environ[provider] = 'ollama'
    for name in ('OLLAMA_MODEL', 'CHAPTER_REVIEW_MODEL'):
        os.environ[name] = model
