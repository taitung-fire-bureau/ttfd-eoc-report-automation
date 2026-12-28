import handler from '../pages/api/hitl/source-candidates';
import { getUserFromRequest, canViewHitlSessionDetail } from '../lib/auth';
import { getHitlSessionById } from '../lib/hitlSessionStore';
import { spawnPythonScriptAsync } from '../lib/pythonRunner';
jest.mock('../lib/auth', () => ({ getUserFromRequest: jest.fn(), canViewHitlSessionDetail: jest.fn() }));
jest.mock('../lib/hitlSessionStore', () => ({ getHitlSessionById: jest.fn() }));
jest.mock('../lib/pythonRunner', () => ({ spawnPythonScriptAsync: jest.fn() }));
const response = () => { const r = { setHeader: jest.fn(), json: jest.fn() }; r.status = jest.fn(() => r); return r; };
beforeEach(() => {
  jest.clearAllMocks(); getUserFromRequest.mockReturnValue({ id: 'u' }); canViewHitlSessionDetail.mockReturnValue(true);
  getHitlSessionById.mockReturnValue({ id: 's', runId: 'saved-run', draftReport: { body: 'saved-body' } });
  spawnPythonScriptAsync.mockResolvedValue({ status: 0, stdout: JSON.stringify({ success: true, runId: 'saved-run', findings: [] }) });
});
test.each([401, 403])('rejects unauthorized %s without reading sources', async code => {
  if (code === 401) getUserFromRequest.mockReturnValue(null); else canViewHitlSessionDetail.mockReturnValue(false);
  const res = response(); await handler({ method: 'GET', query: { sessionId: 's' } }, res);
  expect(res.status).toHaveBeenCalledWith(code); expect(spawnPythonScriptAsync).not.toHaveBeenCalled();
});
test('uses saved version, ignoring client-supplied run and body', async () => {
  const res = response(); await handler({ method: 'GET', query: { sessionId: 's', runId: 'forged', body: 'forged' } }, res);
  expect(spawnPythonScriptAsync).toHaveBeenCalledWith(expect.any(String), { runId: 'saved-run', body: 'saved-body' }, expect.any(Object));
  expect(res.status).toHaveBeenCalledWith(200);
});
test('failure is not an empty successful check', async () => {
  spawnPythonScriptAsync.mockResolvedValue({ status: 0, stdout: JSON.stringify({ success: false, error: '版本不同' }) });
  const res = response(); await handler({ method: 'GET', query: { sessionId: 's' } }, res);
  expect(res.status).toHaveBeenCalledWith(409);
});

test('returns saved chapter audit with session identity and no approval verdict', async () => {
  const chapterSupport = { counts: { narrative_match: 1 }, chapters: [{ title: '交通', items: [] }] };
  spawnPythonScriptAsync.mockResolvedValue({ status: 0, stdout: JSON.stringify({
    success: true, runId: 'saved-run', findings: [], chapterSupport,
  }) });
  const res = response(); await handler({ method: 'GET', query: { sessionId: 's' } }, res);
  expect(res.json).toHaveBeenCalledWith(expect.objectContaining({ sessionId: 's', runId: 'saved-run', chapterSupport }));
  expect(res.json.mock.calls[0][0]).not.toHaveProperty('approved');
});
