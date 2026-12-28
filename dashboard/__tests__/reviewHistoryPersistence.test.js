/** @jest-environment node */
import fs from 'fs';
import os from 'os';
import path from 'path';

test('repeated review decisions and text proposals survive reload without replacing original draft', () => {
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'eoc-review-history-'));
  const previousPath = process.env.HITL_SESSION_PATH;
  const filename = path.join(folder, 'sessions.json');
  process.env.HITL_SESSION_PATH = filename;
  try {
    jest.isolateModules(() => {
      const store = require('../lib/hitlSessionStore');
      const { revisionHash } = require('../lib/textRevision');
      const actor = { id: 'u1', username: 'editor', role: 'editor' };
      const session = store.createHitlSession({ createdBy: actor, runId: 'test-run', draftReport: { body: '3 件，持續處理。' } });
      store.resolveHitlSession({ id: session.id, reviewedBy: actor, decision: 'changes_requested', notes: '補充說明' });
      store.resolveHitlSession({ id: session.id, reviewedBy: actor, decision: 'changes_requested', notes: '確認狀態' });
      store.appendTextRevision(session.id, { baseHash: revisionHash('3 件，持續處理。'), content: '3 件；持續處理。', reason: '標點修正' }, actor);
      store.appendSourceConfirmation(session.id, { department: '社會處', contact: '進駐承辦人', result: '已確認現況', evidenceIds: [] }, actor);
      store.appendSourceConfirmation(session.id, { department: '社會處', contact: '進駐承辦人', result: '補充確認說明', evidenceIds: [] }, actor);
      const persisted = JSON.parse(fs.readFileSync(filename, 'utf8'))[0];
      expect(persisted.reviewHistory.map(event => event.notes)).toEqual(['補充說明', '確認狀態']);
      expect(persisted.draftReport.body).toBe('3 件，持續處理。');
      expect(persisted.textRevisions[0].status).toBe('pending_revalidation');
      expect(persisted.sourceConfirmations.map(record => record.result)).toEqual(['已確認現況', '補充確認說明']);
      expect(persisted.sourceConfirmations[0].recordedBy.id).toBe('u1');
    });
  } finally {
    if (previousPath === undefined) delete process.env.HITL_SESSION_PATH;
    else process.env.HITL_SESSION_PATH = previousPath;
    fs.unlinkSync(filename);
    fs.rmdirSync(folder);
  }
});
