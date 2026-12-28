/**
 * /api/qa 錯誤分流測試（QA 機器人 spawnSync → spawn async + timeout 重構）。
 * 鎖住四條路徑：KB 不存在 503 / Python 逾時 504 / stdout 非合法 JSON 500 / 正常 200。
 *
 * 只 mock getUserFromRequest（登入即可問，角色不限）與 spawnPythonScriptAsync
 * （以 resolve 物件模擬子程序結果，形狀對齊 spawnSync：status/stdout/stderr/timedOut/error）。
 * fs.existsSync 用 spyOn 控制 KB 存在與否；logger mock 掉避免測試輸出雜訊。
 */
import fs from 'fs';

import handler from '../pages/api/qa';
import { getUserFromRequest } from '../lib/auth';
import { spawnPythonScriptAsync } from '../lib/pythonRunner';
import * as qaGuard from '../lib/qaGuard';
import { viaSidecar } from '../lib/qaTransport';

jest.mock('../lib/pythonRunner', () => ({ spawnPythonScriptAsync: jest.fn() }));
// qaGuard 預設放行（ok:true）；併發/限流測試以 mockReturnValueOnce 覆寫成 busy。
jest.mock('../lib/qaGuard', () => ({
    acquire: jest.fn(() => ({ ok: true })),
    release: jest.fn(),
    _reset: jest.fn(),
}));
// sidecar 預設不可達 → 既有測試一律走 spawn fallback；sidecar 測試以 mockResolvedValueOnce 覆寫。
jest.mock('../lib/qaTransport', () => ({
    viaSidecar: jest.fn(async () => ({ ok: false, unreachable: true })),
}));
// 穩定 log 物件（createLogger 每次回同一個），測試才能斷言稽核 log。
jest.mock('../lib/logger', () => {
    const log = { info: jest.fn(), warn: jest.fn(), error: jest.fn(), debug: jest.fn() };
    return { createLogger: () => log };
});
jest.mock('../lib/auth', () => {
    const actual = jest.requireActual('../lib/auth');
    return { __esModule: true, ...actual, getUserFromRequest: jest.fn() };
});

import { createLogger } from '../lib/logger';
const mockLog = createLogger();

function mockRes() {
    const res = {};
    res.status = jest.fn(() => res);
    res.json = jest.fn(() => res);
    return res;
}

function makeReq(body = { question: 'EMIC 怎麼登入？' }) {
    return { method: 'POST', body };
}

describe('POST /api/qa — 錯誤分流（async spawn + timeout）', () => {
    let existsSyncSpy;

    beforeEach(() => {
        jest.clearAllMocks();
        qaGuard._reset();
        getUserFromRequest.mockReturnValue({ username: 'e', role: 'editor' });
        existsSyncSpy = jest.spyOn(fs, 'existsSync').mockReturnValue(true);
    });

    afterEach(() => {
        existsSyncSpy.mockRestore();
    });

    test('KB 不存在 → 503，且不 spawn Python', async () => {
        existsSyncSpy.mockReturnValue(false);
        const res = mockRes();
        await handler(makeReq(), res);
        expect(res.status).toHaveBeenCalledWith(503);
        expect(res.json).toHaveBeenCalledWith(
            expect.objectContaining({ success: false }),
        );
        expect(spawnPythonScriptAsync).not.toHaveBeenCalled();
        expect(mockLog.warn).toHaveBeenCalledWith(
            expect.any(String),
            expect.objectContaining({ errorType: 'kb_missing', latencyMs: expect.any(Number) }),
        );
    });

    test('Python 逾時 → 504', async () => {
        spawnPythonScriptAsync.mockResolvedValue({
            status: null, stdout: '', stderr: '', timedOut: true, error: null,
        });
        const res = mockRes();
        await handler(makeReq(), res);
        expect(res.status).toHaveBeenCalledWith(504);
        expect(res.json).toHaveBeenCalledWith(
            expect.objectContaining({ success: false }),
        );
        expect(mockLog.warn).toHaveBeenCalledWith(
            expect.any(String),
            expect.objectContaining({ errorType: 'timeout', latencyMs: expect.any(Number) }),
        );
    });

    test('stdout 非合法 JSON → 500', async () => {
        spawnPythonScriptAsync.mockResolvedValue({
            status: 0, stdout: 'Traceback (most recent call last): ...', stderr: '', timedOut: false, error: null,
        });
        const res = mockRes();
        await handler(makeReq(), res);
        expect(res.status).toHaveBeenCalledWith(500);
        expect(res.json).toHaveBeenCalledWith(
            expect.objectContaining({ success: false }),
        );
        expect(mockLog.error).toHaveBeenCalledWith(
            expect.any(String),
            expect.objectContaining({ errorType: 'bad_json' }),
        );
    });

    test('正常成功 → 200，回 { success: true, result }', async () => {
        const payload = {
            ok: true,
            matched: true,
            answer: '請至 EMIC 2.0 首頁點選登入。',
            degraded: false,
            sources: [{ slide: 3, title: '系統登入', snippet: '...', score: 0.9 }],
        };
        spawnPythonScriptAsync.mockResolvedValue({
            status: 0, stdout: JSON.stringify(payload), stderr: '', timedOut: false, error: null,
        });
        const res = mockRes();
        await handler(makeReq(), res);
        expect(res.status).toHaveBeenCalledWith(200);
        expect(res.json).toHaveBeenCalledWith({ success: true, result: payload });
        // 成功要記稽核 log（matched/degraded/slides/latencyMs），但不得含 answer 全文。
        expect(mockLog.info).toHaveBeenCalledWith(
            expect.any(String),
            expect.objectContaining({
                matched: true,
                degraded: false,
                slides: [3],
                latencyMs: expect.any(Number),
            }),
        );
        const infoCtx = mockLog.info.mock.calls[0][1];
        expect(JSON.stringify(infoCtx)).not.toContain('請至 EMIC 2.0 首頁點選登入。');
    });

    test('Python exit code 非 0 → 500（執行失敗）', async () => {
        spawnPythonScriptAsync.mockResolvedValue({
            status: 1, stdout: JSON.stringify({ ok: false, error: 'KB 解析失敗' }), stderr: 'boom', timedOut: false, error: null,
        });
        const res = mockRes();
        await handler(makeReq(), res);
        expect(res.status).toHaveBeenCalledWith(500);
        expect(res.json).toHaveBeenCalledWith(
            expect.objectContaining({ success: false, errorCode: 'INTERNAL_ERROR' }),
        );
        expect(mockLog.error).toHaveBeenCalledWith(
            expect.any(String),
            expect.objectContaining({ errorType: 'nonzero_exit', latencyMs: expect.any(Number) }),
        );
    });

    test('未登入 → 401，且不 spawn Python', async () => {
        getUserFromRequest.mockReturnValue(null);
        const res = mockRes();
        await handler(makeReq(), res);
        expect(res.status).toHaveBeenCalledWith(401);
        expect(spawnPythonScriptAsync).not.toHaveBeenCalled();
    });

    test('sidecar 可用 → 200 用 sidecar 結果，且不 spawn Python', async () => {
        const payload = { ok: true, matched: true, answer: '請至 EMIC 登入。', degraded: false, sources: [{ slide: 5 }] };
        viaSidecar.mockResolvedValueOnce({ ok: true, payload });
        const res = mockRes();
        await handler(makeReq(), res);
        expect(res.status).toHaveBeenCalledWith(200);
        expect(res.json).toHaveBeenCalledWith({ success: true, result: payload });
        expect(spawnPythonScriptAsync).not.toHaveBeenCalled();
        expect(mockLog.info).toHaveBeenCalledWith(
            expect.any(String),
            expect.objectContaining({ source: 'sidecar', matched: true }),
        );
    });

    test('sidecar 不可達 → fallback 走 spawn', async () => {
        viaSidecar.mockResolvedValueOnce({ ok: false, unreachable: true });
        spawnPythonScriptAsync.mockResolvedValue({
            status: 0,
            stdout: JSON.stringify({ ok: true, matched: true, answer: 'y', degraded: false, sources: [{ slide: 3 }] }),
            stderr: '', timedOut: false, error: null,
        });
        const res = mockRes();
        await handler(makeReq(), res);
        expect(res.status).toHaveBeenCalledWith(200);
        expect(spawnPythonScriptAsync).toHaveBeenCalled();
        // fallback 成功 log 標記 source:'spawn'，與 sidecar 路徑對照（排查兩路是否讀到不同 KB）。
        expect(mockLog.info).toHaveBeenCalledWith(
            expect.any(String),
            expect.objectContaining({ source: 'spawn', matched: true }),
        );
    });

    test('併發/限流額滿 → 429，且不 spawn Python', async () => {
        qaGuard.acquire.mockReturnValueOnce({ ok: false, reason: 'busy' });
        const res = mockRes();
        await handler(makeReq(), res);
        expect(res.status).toHaveBeenCalledWith(429);
        expect(spawnPythonScriptAsync).not.toHaveBeenCalled();
        expect(mockLog.warn).toHaveBeenCalledWith(
            expect.any(String),
            expect.objectContaining({ errorType: 'busy', latencyMs: expect.any(Number) }),
        );
    });
});
