import { createTextRevision, revisionHash } from '../lib/textRevision';
import { reviewHistory } from '../lib/reviewHistory';

const user = { id: 'editor-1', username: 'editor', role: 'editor' };
const session = { draftReport: { body: '已完成 3 件，持續辦理。', sources: [{ evidence_id: 'E1' }] } };
const input = { baseHash: revisionHash(session.draftReport.body), content: '已完成 3 件；持續辦理。', reason: '調整標點', evidenceIds: ['E1'] };

test('revision records before/after and actor without replacing canonical draft', () => {
  const revision = createTextRevision(session, input, user);
  expect(revision.status).toBe('pending_revalidation');
  expect(revision.before).toBe(session.draftReport.body);
  expect(revision.actor.id).toBe(user.id);
  expect(revision.contentHash).toBe(revisionHash(input.content));
  expect(session.draftReport.body).not.toBe(input.content);
});
test.each([
  [{ ...input, baseHash: 'stale' }, '版本已變更'],
  [{ ...input, content: '已完成 4 件；持續辦理。' }, '數字內容有變更'],
  [{ ...input, evidenceIds: ['OTHER-REPORT'] }, '來源清單'],
  [{ ...input, reason: '' }, '修改理由'],
  [{ ...input, content: session.draftReport.body }, '內容未變更'],
])('rejects invalid edit %#', (request, message) => {
  expect(() => createTextRevision(session, request, user)).toThrow(message);
});
test('approved sessions cannot gain new proposals', () => {
  expect(() => createTextRevision({ ...session, review: { decision: 'approved' } }, input, user)).toThrow('已送出核准');
});
test('later proposals link to latest content and increment version', () => {
  const first = createTextRevision(session, input, user);
  const second = createTextRevision({ ...session, textRevisions: [first] }, {
    ...input, baseHash: first.contentHash, content: '已完成 3 件。持續辦理。',
  }, user);
  expect(second.version).toBe(2);
  expect(second.before).toBe(first.content);
});
test('legacy review is explicit and no absent history is invented', () => {
  expect(reviewHistory({})).toEqual([]);
  expect(reviewHistory({ review: { decision: 'approved' } })[0].legacy).toBe(true);
});
