import handler from '../pages/api/qa-eoc';
import { getUserFromRequest } from '../lib/auth';
import { spawnPythonScriptAsync } from '../lib/pythonRunner';
import { acquire, release } from '../lib/qaGuard';
jest.mock('../lib/auth', () => ({ getUserFromRequest: jest.fn() }));
jest.mock('../lib/pythonRunner', () => ({ spawnPythonScriptAsync: jest.fn() }));
jest.mock('../lib/qaGuard', () => ({ acquire: jest.fn(), release: jest.fn() }));
const result = { ok: true, collection: 'eoc', matched: true, sources: [{ slide: 1, document_title: 'EOC' }] };
const req = { method: 'POST', body: { question: '怎麼產報？' } };
function response() { const r = {}; r.status = jest.fn(() => r); r.json = jest.fn(() => r); return r; }
beforeEach(() => {
    jest.clearAllMocks();
    getUserFromRequest.mockReturnValue({ username: 'operator' });
    acquire.mockReturnValue({ ok: true });
    global.fetch = jest.fn().mockResolvedValue({ ok: true, json: async () => result });
});
test('new sidecar returns named EOC sources without spawn', async () => {
    const r = response(); await handler(req, r);
    expect(fetch.mock.calls[0][0]).toMatch(/\/qa\/eoc$/);
    expect(r.json).toHaveBeenCalledWith({ success: true, result });
    expect(spawnPythonScriptAsync).not.toHaveBeenCalled();
    expect(release).toHaveBeenCalledTimes(1);
});
test('old sidecar 404 falls back only to EOC script', async () => {
    fetch.mockResolvedValue({ ok: false, status: 404 });
    spawnPythonScriptAsync.mockResolvedValue({ status: 0, stdout: JSON.stringify(result) });
    const r = response(); await handler(req, r);
    expect(spawnPythonScriptAsync.mock.calls[0][0]).toMatch(/qa_eoc_query.py$/);
    expect(r.status).toHaveBeenCalledWith(200);
});
test('wrong collection is never returned as EOC', async () => {
    fetch.mockResolvedValue({ ok: true, json: async () => ({ ...result, collection: 'emic' }) });
    const r = response(); await handler(req, r);
    expect(r.status).toHaveBeenCalledWith(503);
});
test('protected sidecar rejection does not bypass token with spawn', async () => {
    fetch.mockResolvedValue({ ok: false, status: 403 });
    const r = response(); await handler(req, r);
    expect(spawnPythonScriptAsync).not.toHaveBeenCalled();
    expect(r.status).toHaveBeenCalledWith(503);
});
test('login required before model invocation', async () => {
    getUserFromRequest.mockReturnValue(null);
    const r = response(); await handler(req, r);
    expect(r.status).toHaveBeenCalledWith(401);
    expect(fetch).not.toHaveBeenCalled();
});
test('rate limit before invocation', async () => {
    acquire.mockReturnValue({ ok: false });
    const r = response(); await handler(req, r);
    expect(r.status).toHaveBeenCalledWith(429);
    expect(fetch).not.toHaveBeenCalled();
});
