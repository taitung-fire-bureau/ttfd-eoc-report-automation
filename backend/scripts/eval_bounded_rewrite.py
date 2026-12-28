"""Offline synthetic cases with the real local judges; never registers or approves reports.

Run: python -m backend.scripts.eval_bounded_rewrite --output data/rewrite-evaluation.json
Scores are observed, never forced to FAIL to trigger a rewrite.
"""
import argparse
import json
import os
from pathlib import Path
from datetime import datetime


CASES = [
    {
        'id': 'missing-source-facts',
        'source': '消防局持續協調救援。警察局持續管制道路。社會處已開設收容場所。農業處正在查證港區設施是否受損。',
        'body': '# 獨立測試報告\n## 重點處置作為\n消防局持續協調救援。\n',
    },
    {
        'id': 'repetitive-coordination',
        'source': '消防局持續協調救援。警察局持續管制道路。社會處已開設收容場所。',
        'body': '# 獨立測試報告\n## 重點處置作為\n'
                '消防局就協調救援的協調工作持續辦理協調救援的協調工作。\n'
                '警察局持續進行道路管制的管制作業，針對道路管制持續進行管制。\n'
                '社會處已經開設了收容場所，收容場所已由社會處開設。\n',
    },
    {
        'id': 'preserve-uncertainty',
        'source': '農業處尚未確認港區設施是否受損，正在查證。海巡署目前未接獲海域災情通報，持續巡查。',
        'body': '# 獨立測試報告\n## 重點處置作為\n'
                '就港區設施是否受損這件事而言，農業處目前尚未確認是否受損，目前正在查證。\n'
                '海巡署目前未接獲海域災情通報，目前持續巡查，持續進行巡查作業。\n',
    },
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True)
    parser.add_argument('--case', choices=[c['id'] for c in CASES])
    args = parser.parse_args()
    # Explicitly local: this command cannot send these cases to a cloud provider.
    for key in ('LLM_PROVIDER', 'AGENT_B_LLM_PROVIDER', 'CHAPTER_REVIEW_LLM_PROVIDER'):
        os.environ[key] = 'ollama'
    # Match the production run_pipeline entrypoint default before settings imports.
    os.environ.setdefault('OLLAMA_MODEL', 'gemma4:12b')
    from backend.agents.agent_b_scorer import agent_b_scorer
    from backend.agents.value_source_gate import value_source_gate
    from backend.services.bounded_rewrite import run_bounded_rewrite
    from backend.config import settings
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    record = {'created_at': datetime.now().astimezone().isoformat(),
              'scope': 'synthetic_local_only_no_approval',
              'judge_model': settings.OLLAMA_MODEL,
              'writer_model': os.getenv('CHAPTER_REVIEW_MODEL', 'gemma4:12b'), 'cases': []}
    for case in CASES:
        if args.case and case['id'] != args.case:
            continue
        state = {'draft_report': {'body': case['body']}, 'value_trace': [], 'active_errors': [],
                 'evidence_chunks': [{'content_summary': case['source'], 'source_type': 'TEST'}]}
        check = value_source_gate(state)
        state.update(check)
        state['numeric_validation'] = {'publicationAllowed':
            check['value_provenance_summary'].get('status') == 'ok' and
            check['value_provenance_summary'].get('unsourced_count') == 0}
        state.update(agent_b_scorer(state))
        initial = state.get('scorecard')
        result = run_bounded_rewrite(state, scorer=agent_b_scorer)
        record['cases'].append({**case, 'initial_scorecard': initial,
                                'final_scorecard': result.get('scorecard'),
                                'final_body': result['draft_report']['body']})
        output.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
        history = result['scorecard']['rewrite_history']
        print(json.dumps({'id': case['id'], 'initial': initial.get('overall_weighted_score'),
                          'final': result['scorecard'].get('overall_weighted_score'),
                          'attempts': len(history['attempts']), 'accepted': history['accepted_count'],
                          'reason': history['reason']}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
