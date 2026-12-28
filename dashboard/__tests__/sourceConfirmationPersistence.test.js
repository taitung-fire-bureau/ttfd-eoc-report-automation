/** @jest-environment node */
import fs from 'fs';
import os from 'os';
import path from 'path';

test('disk reload preserves linked evidence and keeps parent and child confirmations separate', () => {
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'eoc-confirmation-'));
  const filename = path.join(folder, 'sessions.json');
  const previous = process.env.HITL_SESSION_PATH;
  process.env.HITL_SESSION_PATH = filename;
  const actor = { id: 'test', username: 'test', role: 'editor' };
  let parentId, childId, saved;
  const clock = jest.spyOn(Date, 'now');
  try {
    jest.isolateModules(() => {
      const store = require('../lib/hitlSessionStore');
      clock.mockReturnValue(1000);
      const parent = store.createHitlSession({ createdBy: actor, runId: 'RUN-test', draftReport: { body: '原始正文', sources: [{ evidence_id: 'E1', summary: '原始來源' }] } });
      parentId = parent.id;
      saved = store.appendSourceConfirmation(parentId, { department: '測試處', contact: '測試人員', result: '測試紀錄', evidenceIds: ['E1'] }, actor);
      clock.mockReturnValue(2000);
      childId = store.createHitlSession({ createdBy: actor, runId: 'REV-test', draftReport: { body: '修訂正文', sources: [{ evidence_id: 'E1', summary: '修訂來源' }] }, metadata: { parentSessionId: parentId, revisionVersion: 1 } }).id;
    });
    jest.isolateModules(() => {
      const store = require('../lib/hitlSessionStore');
      expect(store.getHitlSessionById(parentId).sourceConfirmations).toEqual([saved]);
      expect(store.getHitlSessionById(childId).sourceConfirmations || []).toEqual([]);
      const record = store.appendSourceConfirmation(childId, { department: '測試處', contact: '另一人員', result: '修訂版測試', evidenceIds: ['E1'] }, actor);
      expect(record.draftHash).not.toBe(saved.draftHash);
      expect(record.sourceSnapshots[0].summary).toBe('修訂來源');
      expect(store.getHitlSessionById(parentId).sourceConfirmations).toEqual([saved]);
      expect(store.getHitlSessionById(childId).sourceConfirmations).toEqual([record]);
      expect(store.getHitlSessionById(childId).review).toBeNull();
      const linkedInput = { department: '測試處', contact: '人員', result: '第一次', evidenceIds: ['E1'], candidateKey: '["route","E1","quote"]' };
      const linked = store.appendSourceConfirmation(childId, linkedInput, actor);
      expect(() => store.appendSourceConfirmation(childId, linkedInput, actor)).toThrow('已有紀錄');
      const updated = store.appendSourceConfirmation(childId, { ...linkedInput, result: '更正說明', recordId: linked.id, recordVersion: 1 }, actor);
      expect(updated.id).toBe(linked.id);
      expect(updated.version).toBe(2);
      expect(updated.history[0].result).toBe('第一次');
      expect(store.getHitlSessionById(childId).sourceConfirmations.filter(item => item.id === linked.id)).toHaveLength(1);
      expect(() => store.appendSourceConfirmation(childId, { ...linkedInput, recordId: linked.id, recordVersion: 1 }, actor)).toThrow('內容已更新');
      const { evaluateReviewRequest } = require('../lib/reviewGuards');
      const reviewed = store.getHitlSessionById(childId);
      const decision = { decision: 'approved', notes: '已查證：測試情境；已確認文字修訂未變更事實。' };
      // A saved/updated confirmation must never override a failing numeric gate.
      expect(evaluateReviewRequest({ ...decision, session: { ...reviewed,
        logicCheck: { numericValidation: { publicationAllowed: false } } } }).ok).toBe(false);
      const ready = { ...reviewed, metadata: { ...reviewed.metadata, revisionId: 'v1' },
        scorecard: { verdict: 'PASS', ai_quality_status: 'OK', overall_weighted_score: 0.95 },
        logicCheck: { numericValidation: { publicationAllowed: true }, freshnessWarnings: ['test'] } };
      expect(evaluateReviewRequest({ session: ready, decision: 'approved', notes: '' }).ok).toBe(false);
      expect(evaluateReviewRequest({ ...decision, session: ready }).ok).toBe(true);
      store.resolveHitlSession({ id: childId, reviewedBy: actor, decision: 'approved', notes: decision.notes });
      const after = store.getHitlSessionById(childId);
      expect(after.reviewHistory).toHaveLength(1);
      expect(after.sourceConfirmations.find(item => item.id === linked.id).history).toHaveLength(1);
      expect(store.getHitlSessionById(parentId).review).toBeNull();
    });
  } finally {
    clock.mockRestore();
    if (previous === undefined) delete process.env.HITL_SESSION_PATH;
    else process.env.HITL_SESSION_PATH = previous;
    if (fs.existsSync(filename)) fs.unlinkSync(filename);
    fs.rmdirSync(folder);
  }
});
