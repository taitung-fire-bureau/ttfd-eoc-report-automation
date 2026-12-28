"""Reuse exact unchanged chapter advice; rebase all citations to the new body."""
import copy
from backend.services.chapter_review import review_chapters, PROMPT_VERSION
from backend.services.scoring_coverage import coverage_manifest


def review_revision_chapters(before, after, previous=None, *, reviewer=None):
    call = reviewer or review_chapters
    old_manifest, new_manifest = coverage_manifest(before), coverage_manifest(after)
    old = [s for s in old_manifest['sections'] if before[s['start']:].startswith('## ')]
    new = [s for s in new_manifest['sections'] if after[s['start']:].startswith('## ')]
    def full():
        result = call(after)
        result['review_mode'] = 'full'
        return result
    if (not previous or previous.get('status') != 'completed'
            or previous.get('version') != PROMPT_VERSION
            or previous.get('body_sha256') != old_manifest['body_sha256']
            or [s['title'] for s in old] != [s['title'] for s in new]
            or len(previous.get('chapters', [])) != len(old)):
        return full()
    prior = previous['chapters']
    # Saved chapter evidence must agree with the original before it can be reused.
    for i, (section, chapter) in enumerate(zip(old, prior)):
        if any(chapter.get(k) != section[k] for k in ('title', 'start', 'end', 'sha256')):
            return full()
        if chapter.get('id') != f'C{i+1}':
            return full()
        for finding in chapter.get('findings', []):
            if (not section['start'] <= finding['start'] < finding['end'] <= section['end']
                    or before[finding['start']:finding['end']] != finding['quote']):
                return full()
    changed = [i for i in range(len(new)) if old[i]['sha256'] != new[i]['sha256']]
    # Send whole changed chapters in a single call; retain exact text and a mapping
    # from that request's offsets to the complete revised report.
    selected, offsets, cursor = [], {}, 0
    for i in changed:
        text = after[new[i]['start']:new[i]['end']]
        offsets[i] = cursor
        selected.append(text)
        cursor += len(text)
    fresh = call(''.join(selected)) if changed else None
    if fresh and fresh.get('status') != 'completed':
        fresh['body_sha256'] = new_manifest['body_sha256']
        fresh['review_mode'] = 'changed_chapters'
        return fresh
    result = copy.deepcopy(fresh or previous)
    result.update(body_sha256=new_manifest['body_sha256'], review_mode='changed_chapters',
                  parent_body_sha256=old_manifest['body_sha256'], reviewed_chapters=len(changed),
                  reused_chapters=len(new)-len(changed), chapters=[])
    result['request_body_sha256'] = fresh.get('body_sha256') if fresh else None
    if not changed:
        result.update(elapsed_seconds=0, raw_response=None)
    result['reused_evidence'] = {'model': previous.get('model'), 'version': previous.get('version'),
                                 'body_sha256': previous['body_sha256'],
                                 'prompt_sha256': previous.get('prompt_sha256')}
    for i, section in enumerate(new):
        reused = i not in changed
        source = prior[i] if reused else fresh['chapters'][changed.index(i)]
        origin = old[i]['start'] if reused else offsets[i]
        shift = section['start'] - origin
        chapter = copy.deepcopy(source)
        chapter.update(section, id=f'C{i+1}', evaluation='reused' if reused else 'reevaluated')
        for finding in chapter['findings']:
            finding['start'] += shift
            finding['end'] += shift
            finding['line'] = after[:finding['start']].count('\n') + 1
            if after[finding['start']:finding['end']] != finding['quote']:
                return full()
        result['chapters'].append(chapter)
    return result
