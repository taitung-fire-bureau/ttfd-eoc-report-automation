import json
from backend.services.chapter_review import review_chapters
from backend.services.revision_chapter_review import review_revision_chapters

BODY = '# 報告\n## 甲\n待命。\n## 乙\n持續查證。\n'

def review(body):
    def caller(_, prompt):
        obj = json.JSONDecoder().raw_decode(prompt)[0]
        return json.dumps({'chapters': [{'id': c['id'], 'score': .8, 'findings': [
            {'line': c['lines'][1]['line'], 'reason': '可改善', 'suggestion': '調整表達'}
        ]} for c in obj['chapters']]})
    return review_chapters(body, caller=caller)

def test_only_changed_chapter_sent_and_all_citations_rebased():
    previous = review(BODY)
    after = BODY.replace('待命。', '正在待命。\n')
    calls = []
    def spy(body):
        calls.append(body)
        return review(body)
    result = review_revision_chapters(BODY, after, previous, reviewer=spy)
    assert len(calls) == 1 and '持續查證' not in calls[0]
    assert result['reviewed_chapters'] == 1 and result['reused_chapters'] == 1
    assert result['chapters'][1]['evaluation'] == 'reused'
    for chapter in result['chapters']:
        for f in chapter['findings']:
            assert after[f['start']:f['end']] == f['quote']
            assert after.splitlines()[f['line']-1] == f['quote']
    assert previous['chapters'][1]['findings'][0]['line'] == 5

def test_unchanged_chapters_no_llm_even_when_preamble_moves():
    def fail(_):
        raise AssertionError('No model needed')
    result = review_revision_chapters(BODY, '\n'+BODY, review(BODY), reviewer=fail)
    assert result['reviewed_chapters'] == 0 and result['elapsed_seconds'] == 0
    assert result['chapters'][0]['findings'][0]['line'] == 4

def test_invalid_prior_or_structure_change_falls_back_full():
    prior = review(BODY)
    prior['body_sha256'] = 'invalid'
    calls = []
    def spy(body):
        calls.append(body)
        return review(body)
    assert review_revision_chapters(BODY, BODY, prior, reviewer=spy)['review_mode'] == 'full'
    after = BODY.replace('## 乙', '## 丙')
    assert review_revision_chapters(BODY, after, review(BODY), reviewer=spy)['review_mode'] == 'full'
    assert calls == [BODY, after]
