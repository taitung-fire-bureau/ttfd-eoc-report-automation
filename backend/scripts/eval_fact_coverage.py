"""Offline fact checklist calibration with labeled cases and repeatable local calls."""
import argparse
import json
from pathlib import Path
from backend.scripts.eval_quality_sensitivity import full_report
from backend.services.fact_coverage_review import review_fact_coverage

FACTS = [
    {'id': 'F1', 'text': '消防局持續協調救援。'},
    {'id': 'F2', 'text': '警察局持續管制道路。'},
    {'id': 'F3', 'text': '社會處已開設收容場所。'},
    {'id': 'F4', 'text': '農業處正在查證港區設施是否受損。'},
]
COMPLETE = ''.join(f['text'] for f in FACTS)
CASES = [
    ('complete', COMPLETE, ['covered'] * 4),
    ('missing', FACTS[0]['text'], ['covered', 'missing', 'missing', 'missing']),
    ('contradicted', COMPLETE.replace(FACTS[3]['text'], '農業處已確認港區設施無受損。'),
     ['covered', 'covered', 'covered', 'contradicted']),
    ('paraphrase', '消防局救援協調工作持續進行。道路由警察局持續管制。收容場所已由社會處開設。港區設施有無受損，農業處仍在查證。', ['covered'] * 4),
]

# Constrain syntax at generation time; exact IDs, citations and meaning still need validation.
SCHEMA = {'type': 'object', 'required': ['facts'], 'additionalProperties': False,
    'properties': {'facts': {'type': 'array', 'minItems': 4, 'maxItems': 4, 'items': {
        'type': 'object', 'required': ['id', 'status', 'citations', 'reason'], 'additionalProperties': False,
        'properties': {
            'id': {'type': 'string', 'enum': [f['id'] for f in FACTS]},
            'status': {'type': 'string', 'enum': ['covered', 'missing', 'contradicted', 'uncertain']},
            'reason': {'type': 'string'},
            'citations': {'type': 'array', 'items': {'type': 'object', 'required': ['line'],
                'additionalProperties': False, 'properties': {'line': {'type': 'integer'}}}}
        }}}}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True)
    parser.add_argument('--repeats', type=int, default=2)
    parser.add_argument('--model', default='gemma4:12b')
    args = parser.parse_args()
    if not 1 <= args.repeats <= 10:
        parser.error('--repeats must be 1..10')
    from backend.isa.primitives import call_ollama_chat
    from backend.config import settings
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    result = {'production_changed': False, 'model': args.model, 'response_schema': SCHEMA, 'cases': []}
    for repeat in range(args.repeats):
        for name, content, expected in CASES:
            def caller(system, prompt):
                return call_ollama_chat(system, prompt, model=args.model,
                    base_url=settings.OLLAMA_BASE_URL, timeout=90, response_format=SCHEMA,
                    context_window=32768, thinking=False, temperature=0,
                    max_tokens=2048, seed=101+repeat, reject_truncated=True)
            review = review_fact_coverage(full_report(content), FACTS, caller=caller)
            observed = {r['id']: r['status'] for r in review['facts']}
            expected_map = dict(zip((f['id'] for f in FACTS), expected))
            row = {'case': name, 'repeat': repeat+1, 'expected': expected_map,
                   'exact_match': observed == expected_map, 'review': review}
            result['cases'].append(row)
            output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
            print(json.dumps({'case': name, 'repeat': repeat+1, 'score': review['score'],
                              'exact_match': row['exact_match'], 'reason': review.get('reason')}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
