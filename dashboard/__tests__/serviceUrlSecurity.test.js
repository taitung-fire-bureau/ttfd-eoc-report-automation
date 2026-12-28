import http from 'node:http';
import https from 'node:https';
import { trustedServiceUrl } from '../lib/trustedUrl';
import { viaSidecar } from '../lib/qaTransport';
import { fetchTtfdHtml } from '../pages/api/data';
jest.mock('../lib/pythonRunner', () => ({ spawnPythonScriptAsync: jest.fn() }));

const oldUrl = process.env.QA_SIDECAR_URL;
const oldFetch = global.fetch;
afterEach(() => {
    if (oldUrl === undefined) delete process.env.QA_SIDECAR_URL; else process.env.QA_SIDECAR_URL = oldUrl;
    global.fetch = oldFetch; jest.restoreAllMocks();
});
test.each(['https://service.example.invalid', 'http://127.0.0.1:8100', 'http://localhost:8100', 'http://[::1]:8100'])('allows %s', async url => {
    expect(trustedServiceUrl(url).protocol).toMatch(/^https?:$/);
    process.env.QA_SIDECAR_URL = url;
    global.fetch = jest.fn().mockResolvedValue({ ok: true, json: async () => ({ ok: true }) });
    expect((await viaSidecar('q')).ok).toBe(true);
    expect(global.fetch.mock.calls[0][1].redirect).toBe('error');
});
test.each(['http://service.example.invalid', 'http://localhost.example.invalid', 'http://[::2]', 'ftp://127.0.0.1', 'file:///tmp/data', 'invalid'])('rejects %s without network and falls back', async url => {
    process.env.QA_SIDECAR_URL = url; global.fetch = jest.fn();
    const plain = jest.spyOn(http, 'request'); const secure = jest.spyOn(https, 'request');
    expect(await viaSidecar('q')).toEqual({ ok: false, unreachable: true });
    expect(global.fetch).not.toHaveBeenCalled();
    await expect(fetchTtfdHtml(url, true)).rejects.toMatchObject({ reason: 'config' });
    expect(plain).not.toHaveBeenCalled(); expect(secure).not.toHaveBeenCalled();
});
