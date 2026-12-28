import { createSourceConfirmation } from '../lib/sourceConfirmation';
const session = { id: 's1', runId: 'r1', draftReport: { body: '收容 421 人', sources: [{ evidence_id: 'E1', summary: '社會處：421 人', observation_time: '2026-09-19T12:00:00+08:00' }] } };
const user = { id: 'u1', username: 'editor', displayName: '登錄者' };
const input = { department: '社會處', contact: '進駐承辦人', result: '已確認新增收容，請來源單位更新。', evidenceIds: ['E1'], recordedBy: { id: 'forged' }, recordedAt: 'fake' };
test('server stamps actor, time, draft and saved source; does not claim contact edited source', () => {
  const record = createSourceConfirmation(session, input, user);
  expect(record.recordedBy.id).toBe('u1');
  expect(Number.isNaN(Date.parse(record.recordedAt))).toBe(false);
  expect(record.contact).toBe('進駐承辦人');
  expect(record.sourceSnapshots).toEqual(session.draftReport.sources);
  expect(record.draftHash).toHaveLength(64);
  expect(record.sourceModifiedBy).toBeUndefined();
  expect(session.draftReport.body).toBe('收容 421 人');
});
test.each([
  [{ ...input, department: '' }, '確認局處'],
  [{ ...input, contact: '' }, '聯繫對象'],
  [{ ...input, result: '' }, '確認結果'],
  [{ ...input, evidenceIds: ['OTHER'] }, '不屬於本次'],
  [{ ...input, evidenceIds: [] }, '至少選擇'],
])('rejects missing or unrelated evidence %#', (body, message) => {
  expect(() => createSourceConfirmation(session, body, user)).toThrow(message);
});
test('old session without saved sources is explicitly unlinked', () => {
  expect(createSourceConfirmation({ id: 's2', draftReport: 'old' }, { ...input, evidenceIds: [] }, user).sourceStatus).toBe('unavailable');
});
