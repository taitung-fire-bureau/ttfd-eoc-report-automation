/**
 * /api/qa-meta 測試（T4，DEVLOG-035）。
 * 鎖住：非 admin → 403 且不讀檔；admin GET → 200 回 metadata（去 chunks、帶 chunkCount）；KB 缺 → 503。
 * fs.existsSync/readFileSync 以 spyOn 控制；不碰真 KB。
 */
import fs from 'fs';

import handler from '../pages/api/qa-meta';
import { getUserFromRequest } from '../lib/auth';

jest.mock('../lib/logger', () => ({
    createLogger: () => ({ info: jest.fn(), warn: jest.fn(), error: jest.fn(), debug: jest.fn() }),
}));
jest.mock('../lib/auth', () => {
    const actual = jest.requireActual('../lib/auth');
    return { __esModule: true, ...actual, getUserFromRequest: jest.fn() };
});

function mockRes() {
    const res = {};
    res.status = jest.fn(() => res);
    res.json = jest.fn(() => res);
    return res;
}

const KB = {
    version: 1,
    ingest_version: 2,
    source: '教育訓練教材.pptx',
    source_file_hash: 'a'.repeat(64),
    model: 'paraphrase-multilingual-MiniLM-L12-v2',
    embedding_model: 'paraphrase-multilingual-MiniLM-L12-v2',
    built_at: '2026-06-13T08:37:00',
    chunks: [{ slide: 1 }, { slide: 2 }, { slide: 3 }],
};

describe('GET /api/qa-meta — admin KB metadata', () => {
    let existsSpy;
    let readSpy;

    beforeEach(() => {
        jest.clearAllMocks();
        existsSpy = jest.spyOn(fs, 'existsSync').mockReturnValue(true);
        readSpy = jest.spyOn(fs, 'readFileSync').mockReturnValue(JSON.stringify(KB));
    });
    afterEach(() => {
        existsSpy.mockRestore();
        readSpy.mockRestore();
    });

    test('非 admin → 403，且不讀檔', () => {
        getUserFromRequest.mockReturnValue({ username: 'r', role: 'reviewer' });
        const res = mockRes();
        handler({ method: 'GET' }, res);
        expect(res.status).toHaveBeenCalledWith(403);
        expect(readSpy).not.toHaveBeenCalled();
    });

    test('admin GET → 200，metadata 去掉 chunks、帶 chunkCount', () => {
        getUserFromRequest.mockReturnValue({ username: 'a', role: 'admin' });
        const res = mockRes();
        handler({ method: 'GET' }, res);
        expect(res.status).toHaveBeenCalledWith(200);
        const body = res.json.mock.calls[0][0];
        expect(body.success).toBe(true);
        expect(body.meta.chunks).toBeUndefined();
        expect(body.meta.chunkCount).toBe(3);
        expect(body.meta.ingest_version).toBe(2);
        expect(body.meta.embedding_model).toContain('MiniLM');
    });

    test('KB 不存在 → 503', () => {
        getUserFromRequest.mockReturnValue({ username: 'a', role: 'admin' });
        existsSpy.mockReturnValue(false);
        const res = mockRes();
        handler({ method: 'GET' }, res);
        expect(res.status).toHaveBeenCalledWith(503);
    });
});
