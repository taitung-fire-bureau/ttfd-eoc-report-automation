"""Offline replay of archived tables; no live collection or review mutation."""
import argparse
import hashlib
import json
import tempfile
from pathlib import Path

from backend.services.board_export import DEFAULT_EXPORT_DIR, build_state, load_tables, report_cutoffs


FIELDS = {'evacuation_rows': ('鄉鎮市', '村里'), 'shelter_rows': ('鄉鎮市', '收容場所'),
          'water_facility': ('單位別',), 'casualty_rows': ('鄉鎮市別',),
          'traffic_incidents': ('來源單位',)}
EXPECTED = {('evacuation_rows', '鄉鎮市'): 'evacuation.country',
            ('evacuation_rows', '村里'): 'evacuation.village',
            ('shelter_rows', '鄉鎮市'): 'shelter.country',
            ('shelter_rows', '收容場所'): 'shelter.house',
            ('water_facility', '單位別'): 'unit.unit',
            ('casualty_rows', '鄉鎮市別'): 'casualties.country',
            ('traffic_incidents', '來源單位'): 'unit.unit'}


def verify_links(tables, state):
    counts = {'matched': 0, 'missing': 0, 'mismatch': 0}
    errors = []
    registry = state.get('_value_source_registry') or {}
    for key, fields in FIELDS.items():
        for index, row in enumerate(state.get(key) or []):
            for field in fields:
                if not str(row.get(field) or '').strip():
                    continue
                location = f'{key}|{index}|{field}'
                source = registry.get(location)
                if not source:
                    counts['missing'] += 1
                    continue
                table, _, column = source.get('source_field', '').partition('.')
                record = source.get('source_record_id', '')
                candidates = [r for r in tables.get(table, []) if f"{table}#{r.get('id')}" == record]
                valid = (source.get('source_field') == EXPECTED[(key, field)] and
                         len(candidates) == 1 and str(candidates[0].get(column) or '').strip() == str(row[field]).strip())
                if valid and key in ('water_facility', 'traffic_incidents'):
                    joined = source.get('joined_from') or {}
                    join_table = 'water' if key == 'water_facility' else 'eventdetail'
                    joined_rows = [r for r in tables.get(join_table, []) if f"{join_table}#{r.get('id')}" == joined.get('source_record_id')]
                    valid = len(joined_rows) == 1 and str(joined_rows[0].get('unit_id')) == str(candidates[0].get('id'))
                counts['matched' if valid else 'mismatch'] += 1
                if not valid:
                    errors.append(location)
    return {**counts, 'mismatch_locations': errors}


def verify_saved_alignment(state):
    """Use production save/read functions, exclusively against a temporary DB."""
    from backend.services.report_composer import compose_markdown_with_values
    from backend.services.chapter_support import chapter_support
    from backend.services.revision_validation import save_context
    from backend.scripts.review_source_candidates import inspect_saved
    body, trace = compose_markdown_with_values(state)
    generated = {**state, 'draft_report': {'body': body}, 'value_trace': trace}
    expected = chapter_support(generated)
    with tempfile.TemporaryDirectory(prefix='eoc-source-replay-') as directory:
        database = Path(directory) / 'replay.sqlite'
        save_context('OFFLINE-SOURCE-REPLAY', generated, body, db_path=database)
        actual = inspect_saved('OFFLINE-SOURCE-REPLAY', body, database)['chapterSupport']
    return {'status': 'matched' if actual == expected else 'mismatch',
            'chapters': len(actual['chapters']), 'counts': actual['counts']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--export-dir', default=str(DEFAULT_EXPORT_DIR))
    parser.add_argument('--output', required=True)
    parser.add_argument('--verify-persistence', action='store_true')
    args = parser.parse_args()
    directory = Path(args.export_dir)
    tables = load_tables(directory)
    results = []
    for event in tables.get('eventheader', []):
        identity = event.get('id')
        title = event.get('title') or event.get('name') or str(identity)
        cutoffs = report_cutoffs(tables, int(identity))
        if not cutoffs:
            results.append({'event_id': identity, 'event': title, 'status': 'no_report'})
            continue
        seq = cutoffs[-1][0]
        try:
            state = build_state(tables, title, seq, header_id=int(identity))
            result = {'event_id': identity, 'event': title, 'seq': seq,
                      'status': 'replayed', **verify_links(tables, state)}
            if args.verify_persistence:
                result['persistence'] = verify_saved_alignment(state)
            results.append(result)
        except (ValueError, KeyError, IndexError, TypeError) as error:
            results.append({'event_id': identity, 'event': title, 'status': 'failed', 'error_type': type(error).__name__})
    report = {'scope': '歷史原始匯出最新報次回放，僅驗證七種文字欄位來源連結；不是當時正式報告或現況事實驗證。',
              'input_sha256': {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(directory.glob('*.tsv'))},
              'results': results}
    path = Path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'events': len(results), 'replayed': sum(r['status'] == 'replayed' for r in results),
                      'with_links': sum(r.get('matched', 0) > 0 for r in results),
                      **{k: sum(r.get(k, 0) for r in results) for k in ('matched', 'missing', 'mismatch')},
                      'failed': [r for r in results if r['status'] == 'failed'],
                      'persistence_matched': sum(r.get('persistence', {}).get('status') == 'matched' for r in results),
                      'persistence_mismatch': sum(r.get('persistence', {}).get('status') == 'mismatch' for r in results)}, ensure_ascii=False))


if __name__ == '__main__':
    main()
