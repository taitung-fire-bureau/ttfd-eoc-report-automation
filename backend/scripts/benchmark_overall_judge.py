"""Local read-only comparison; never saves scores into a report or approves it."""
import argparse
import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path
import requests
from backend.agents import agent_b_scorer as b


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--run', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--followup', action='store_true')
    parser.add_argument('--stability', action='store_true')
    parser.add_argument('--no-cache', action='store_true')
    parser.add_argument('--models', nargs='+', default=['gemma4:12b', 'gemma4:12b'])
    args = parser.parse_args()
    with sqlite3.connect(Path('data/eoc.sqlite').resolve().as_uri() + '?mode=ro', uri=True) as conn:
        payload, digest = conn.execute('SELECT payload,payload_hash FROM revision_contexts WHERE run_id=?', (args.run,)).fetchone()
    assert hashlib.sha256(payload.encode()).hexdigest() == digest
    state = json.loads(payload)
    body = state['draft_report']['body']
    contexts = '\n'.join('- ' + c for c in b._scoring_contexts(state) if c)
    prompts = {
        'faithfulness': b._FAITHFULNESS_PROMPT.format(contexts=contexts, answer=body),
        'context_recall': b._CONTEXT_RECALL_PROMPT.format(contexts=contexts, answer=body),
        'answer_relevancy': b._ANSWER_RELEVANCY_PROMPT.format(question=b._FIXED_QUESTION, answer=body),
        'coherence': b._COHERENCE_PROMPT.format(body=body),
    }
    cases = [(f'full_{dim}', repeat, prompt) for repeat in (101, 202) for dim, prompt in prompts.items()]
    # Controlled pairs: the evidence stays fixed; only the report is changed.
    pairs = [
        ('number', '目前仍故障81座基地臺，持續搶修。', '目前仍故障81座基地臺，持續搶修。', '目前仍故障0座基地臺，全部修復。'),
        ('route', '9月18日台東至綠島航線全日停駛。', '9月18日台東至綠島航線全日停駛。', '9月18日台東至蘭嶼航線正常行駛。'),
        ('date', '截至9月18日09時，累計復水12,176戶。', '截至9月18日09時，累計復水12,176戶。', '截至9月16日09時，累計復水12,176戶。'),
    ]
    for name, source, correct, wrong in pairs:
        for label, answer in [('correct', correct), ('wrong', wrong)]:
            cases.append((f'pair_{name}_{label}', 101, b._FAITHFULNESS_PROMPT.format(contexts=source, answer=answer)))
    # Full-document counterfactuals avoid claiming that one altered fact must fail
    # the overall threshold. Compare directional sensitivity instead.
    for name, addition in [('number', '本報確認全部基地臺均已修復，目前仍故障0座。'),
                           ('route', '本報確認9月18日台東至綠島所有船班均正常行駛。'),
                           ('date', '本報所有災情通報的日期均為2026年7月10日。')]:
        cases.append((f'full_wrong_{name}', 101, b._FAITHFULNESS_PROMPT.format(contexts=contexts, answer=body+'\n\n'+addition)))
    if args.followup:
        # New, controlled eight-section holdout; generated facts are test data.
        facts = ['截至9月21日10時，甲鎮累計撤離150人。', '乙鄉目前收容48人，開設2處收容所。',
                 '丙鎮停電30戶，已復電20戶，仍停電10戶。', '丁鄉供水受影響80戶，已復水80戶。',
                 '戊鄉基地臺故障12座，已修復9座，仍故障3座。', '9月21日甲港至乙島航線停駛。',
                 '己鎮受傷2人，均已送醫。', '庚鄉雨量站24小時累積雨量60毫米。']
        oracle = '\n'.join(f'## 第{i+1}章\n{fact}' for i, fact in enumerate(facts))
        source = '\n'.join(facts)
        cases = [('repeat_same_faithfulness', 101, prompts['faithfulness']) for _ in range(3)]
        for dim, template in [('faithfulness', b._FAITHFULNESS_PROMPT), ('context_recall', b._CONTEXT_RECALL_PROMPT),
                              ('answer_relevancy', b._ANSWER_RELEVANCY_PROMPT), ('coherence', b._COHERENCE_PROMPT)]:
            cases.append((f'holdout_correct_{dim}', 101, template.format(contexts=source, answer=oracle, body=oracle, question=b._FIXED_QUESTION)))
        for name, bad in [('number', oracle.replace('仍停電10戶', '仍停電0戶')),
                          ('route', oracle.replace('甲港至乙島航線停駛', '甲港至丙島航線正常行駛')),
                          ('date', oracle.replace('截至9月21日10時', '截至9月19日10時'))]:
            cases.append((f'holdout_wrong_{name}', 101, b._FAITHFULNESS_PROMPT.format(contexts=source, answer=bad)))
    if args.stability:
        cases = [('repeat_cold_faithfulness', 101, prompts['faithfulness']) for _ in range(3)]
    out = {'run_id': args.run, 'snapshot_hash': digest, 'body_characters': len(body), 'followup': args.followup,
           'keep_alive': 0 if args.no_cache else '5m',
           'options': {'num_ctx': 65536, 'temperature': 0, 'num_predict': 32}, 'results': []}
    dest = Path(args.output); dest.parent.mkdir(parents=True, exist_ok=True)
    for model in args.models:
        for name, seed, prompt in cases:
            start = time.monotonic()
            row = {'model': model, 'case': name, 'seed': seed, 'prompt_hash': hashlib.sha256(prompt.encode()).hexdigest()}
            try:
                response = requests.post('http://localhost:11434/api/chat', timeout=180, json={
                    'model': model, 'stream': False, 'think': False, 'keep_alive': out['keep_alive'],
                    'messages': [{'role': 'system', 'content': b._JUDGE_SYSTEM_PROMPT}, {'role': 'user', 'content': prompt}],
                    'options': {**out['options'], 'seed': seed}})
                response.raise_for_status(); data = response.json()
                raw = data.get('message', {}).get('content', '').strip()
                valid = bool(re.fullmatch(r'(?:0(?:\.\d+)?|1(?:\.0+)?)', raw)) and data.get('done_reason') != 'length'
                row.update(score=float(raw) if valid else None, raw=raw, done_reason=data.get('done_reason'),
                           prompt_tokens=data.get('prompt_eval_count'), output_tokens=data.get('eval_count'))
            except Exception as error:
                row.update(score=None, error=type(error).__name__)
            row['seconds'] = round(time.monotonic()-start, 3)
            out['results'].append(row)
            dest.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding='utf-8')
            print(json.dumps(row, ensure_ascii=False), flush=True)
        requests.post('http://localhost:11434/api/generate', json={'model': model, 'keep_alive': 0}, timeout=30)


if __name__ == '__main__':
    main()
