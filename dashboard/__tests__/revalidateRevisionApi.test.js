import handler from '../pages/api/hitl/revalidate-revision';
import { getUserFromRequest, canCreateHitlSession, canViewHitlSessionDetail } from '../lib/auth';
import { getHitlSessionById, appendRevisionValidation, createHitlSession, attachWorkflowRuntime, linkRevisionSession } from '../lib/hitlSessionStore';
import { spawnPythonScriptAsync, spawnPythonScript } from '../lib/pythonRunner';
jest.mock('../lib/auth', () => ({ getUserFromRequest: jest.fn(), canCreateHitlSession: jest.fn(), canViewHitlSessionDetail: jest.fn() }));
jest.mock('../lib/hitlSessionStore', () => ({ getHitlSessionById: jest.fn(), appendRevisionValidation: jest.fn(), createHitlSession: jest.fn(), linkRevisionSession: jest.fn(), attachWorkflowRuntime: jest.fn() }));
jest.mock('../lib/pythonRunner', () => ({ spawnPythonScriptAsync: jest.fn(), spawnPythonScript: jest.fn() }));
const response = () => { const res = { setHeader: jest.fn(), json: jest.fn() }; res.status = jest.fn(() => res); return res; };
const revision = { id: 'v1', content: 'server content', contentHash: 'hash' };
const parent = { id: 's1', runId: 'run1', draftReport: 'original', textRevisions: [revision] };
beforeEach(() => {
  jest.clearAllMocks();
  getUserFromRequest.mockReturnValue({ id: 'u1', username: 'tester' });
  canCreateHitlSession.mockReturnValue(true); canViewHitlSessionDetail.mockReturnValue(true);
  getHitlSessionById.mockReturnValue(parent);
  spawnPythonScriptAsync.mockResolvedValue({ status: 0, stdout: JSON.stringify({ success: true,
    result: { id: 'a1', status: 'blocked', contentHash: 'hash', reasons: ['來源未通過'] } }) });
});
const request = { method: 'POST', body: { sessionId: 's1', revisionId: 'v1', content: 'forged', actor: 'admin' } };
test('requires permission before executing a check', async () => {
  canViewHitlSessionDetail.mockReturnValue(false);
  const res = response(); await handler(request, res);
  expect(res.status).toHaveBeenCalledWith(403); expect(spawnPythonScriptAsync).not.toHaveBeenCalled();
});
test('uses server proposal and actor; blocked result cannot create review session', async () => {
  const res = response(); await handler(request, res);
  expect(spawnPythonScriptAsync.mock.calls[0][1]).toEqual({ runId: 'run1', revision, original: 'original', actor: 'tester', previousChapterReview: null });
  expect(appendRevisionValidation).toHaveBeenCalled(); expect(createHitlSession).not.toHaveBeenCalled();
  expect(res.status).toHaveBeenCalledWith(200);
});
test('a newer proposal during the check cannot be replaced', async () => {
  getHitlSessionById.mockReturnValueOnce(parent).mockReturnValue({ ...parent, textRevisions: [{ id: 'v2' }] });
  const res = response(); await handler(request, res);
  expect(res.status).toHaveBeenCalledWith(409); expect(createHitlSession).not.toHaveBeenCalled();
});
test('timeout never creates an approval target', async () => {
  spawnPythonScriptAsync.mockResolvedValue({ timedOut: true });
  const res = response(); await handler(request, res);
  expect(res.status).toHaveBeenCalledWith(500); expect(createHitlSession).not.toHaveBeenCalled();
});
test('passed saved revision creates a linked independent review and starts runtime', async () => {
  const result = { id: 'attempt1', runId: 'REV-1', status: 'ready_for_review', contentHash: 'hash',
    draftReport: { body: 'checked text' }, numericValidation: { reportSeq: 3, publicationAllowed: true } };
  spawnPythonScriptAsync.mockResolvedValue({ status: 0, stdout: JSON.stringify({ success: true, result }) });
  const child = { id: 'child', runId: 'REV-1', metadata: {}, logicCheck: {}, draftReport: result.draftReport };
  createHitlSession.mockReturnValue(child);
  spawnPythonScript.mockReturnValue({ status: 0, stdout: JSON.stringify({ threadId: 'thread1' }) });
  attachWorkflowRuntime.mockReturnValue({ ...child, workflowRuntime: { threadId: 'thread1' } });
  const res = response(); await handler(request, res);
  expect(createHitlSession.mock.calls[0][0].metadata.parentSessionId).toBe('s1');
  expect(linkRevisionSession).toHaveBeenCalledWith('s1', 'v1', 'attempt1', 'child');
  expect(res.json.mock.calls[0][0].session.workflowRuntime.threadId).toBe('thread1');
});
