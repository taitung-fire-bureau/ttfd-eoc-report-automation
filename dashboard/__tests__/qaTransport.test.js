/**
 * qaTransport.viaSidecar — sidecar 內部鑑權 header 測試（DEVLOG-035 補強）。
 * 鎖住：QA_SIDECAR_TOKEN 有設 → 帶 x-qa-sidecar-token；未設 → 不帶該 header。
 *
 * 用真實 qaTransport（不像 qaApi.test.js 把它整個 mock 掉）；mock global.fetch 觀察送出的 headers。
 * pythonRunner mock 掉避免載入真實 spawn 相依（viaSpawn 此測試不觸發）。
 */
jest.mock('../lib/pythonRunner', () => ({ spawnPythonScriptAsync: jest.fn() }));

import { randomBytes } from 'crypto';
import { viaSidecar } from '../lib/qaTransport';

function okFetch() {
    return jest.fn(async () => ({ ok: true, json: async () => ({ ok: true, matched: false }) }));
}

describe('viaSidecar — x-qa-sidecar-token header', () => {
    const origFetch = global.fetch;
    const origToken = process.env.QA_SIDECAR_TOKEN;

    afterEach(() => {
        global.fetch = origFetch;
        if (origToken === undefined) delete process.env.QA_SIDECAR_TOKEN;
        else process.env.QA_SIDECAR_TOKEN = origToken;
    });

    test('QA_SIDECAR_TOKEN 有設 → 送 x-qa-sidecar-token', async () => {
        const token = randomBytes(32).toString('hex');
        process.env.QA_SIDECAR_TOKEN = token;
        global.fetch = okFetch();
        await viaSidecar('EMIC 怎麼登入？');
        expect(global.fetch).toHaveBeenCalledTimes(1);
        const [, opts] = global.fetch.mock.calls[0];
        expect(opts.headers['x-qa-sidecar-token']).toBe(token);
        expect(opts.headers['Content-Type']).toBe('application/json');
    });

    test('QA_SIDECAR_TOKEN 未設 → 不帶 token header（不破壞既有開發體驗）', async () => {
        delete process.env.QA_SIDECAR_TOKEN;
        global.fetch = okFetch();
        await viaSidecar('EMIC 怎麼登入？');
        const [, opts] = global.fetch.mock.calls[0];
        expect(opts.headers['x-qa-sidecar-token']).toBeUndefined();
        expect(opts.headers['Content-Type']).toBe('application/json');
    });

    test('回傳形狀不變：2xx → { ok:true, payload }', async () => {
        delete process.env.QA_SIDECAR_TOKEN;
        global.fetch = okFetch();
        const r = await viaSidecar('q');
        expect(r.ok).toBe(true);
        expect(r.payload).toEqual({ ok: true, matched: false });
    });

    test('非 2xx（如 403 token 不符）→ { ok:false, unreachable:true }，乾淨 fallback', async () => {
        process.env.QA_SIDECAR_TOKEN = randomBytes(32).toString('hex');
        global.fetch = jest.fn(async () => ({ ok: false, status: 403, json: async () => ({}) }));
        const r = await viaSidecar('q');
        expect(r).toEqual({ ok: false, unreachable: true });
    });
});
