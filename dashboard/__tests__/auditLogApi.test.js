/**
 * /api/audit-log DELETE 授權測試（DEVLOG-011）。
 * 鎖住「清除稽核快照只有 admin 能做」這條安全行為——非 admin 不可清、且確實沒寫檔。
 *
 * 只 mock getUserFromRequest（角色由測試指定）；hasRole 用真實邏輯（requireActual），
 * 確保測的是真正的角色判斷。atomicWrite / logger mock 掉以避免真實 IO / 日誌雜訊。
 */
import fs from 'fs';
import handler from '../pages/api/audit-log';
import { getUserFromRequest } from '../lib/auth';
import { atomicWriteFileSync } from '../lib/atomicWrite';

jest.mock('../lib/atomicWrite', () => ({ atomicWriteFileSync: jest.fn() }));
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

describe('DELETE /api/audit-log — 清除限 admin (DEVLOG-011)', () => {
    beforeEach(() => jest.clearAllMocks());

    test('未登入 → 401，且未清除', async () => {
        getUserFromRequest.mockReturnValue(null);
        const res = mockRes();
        await handler({ method: 'DELETE' }, res);
        expect(res.status).toHaveBeenCalledWith(401);
        expect(atomicWriteFileSync).not.toHaveBeenCalled();
    });

    test('editor → 403，且未清除', async () => {
        getUserFromRequest.mockReturnValue({ username: 'e', role: 'editor' });
        const res = mockRes();
        await handler({ method: 'DELETE' }, res);
        expect(res.status).toHaveBeenCalledWith(403);
        expect(atomicWriteFileSync).not.toHaveBeenCalled();
    });

    test('reviewer → 403（稽核紀錄連 reviewer 也不能清）', async () => {
        getUserFromRequest.mockReturnValue({ username: 'r', role: 'reviewer' });
        const res = mockRes();
        await handler({ method: 'DELETE' }, res);
        expect(res.status).toHaveBeenCalledWith(403);
        expect(atomicWriteFileSync).not.toHaveBeenCalled();
    });

    test('admin → 200，且確實寫入空陣列清空', async () => {
        getUserFromRequest.mockReturnValue({ username: 'a', role: 'admin' });
        const res = mockRes();
        await handler({ method: 'DELETE' }, res);
        expect(res.status).toHaveBeenCalledWith(200);
        expect(atomicWriteFileSync).toHaveBeenCalledTimes(1);
        const written = atomicWriteFileSync.mock.calls[0][1];
        expect(JSON.parse(written)).toEqual([]);
    });
});

describe('POST /api/audit-log enrich fields', () => {
    let storedLogs;
    let existsSpy;
    let readSpy;
    let writeSpy;

    beforeEach(() => {
        jest.clearAllMocks();
        storedLogs = [];
        getUserFromRequest.mockReturnValue({ username: 'editor', role: 'editor' });
        existsSpy = jest.spyOn(fs, 'existsSync').mockReturnValue(true);
        readSpy = jest.spyOn(fs, 'readFileSync').mockImplementation(() => JSON.stringify(storedLogs));
        writeSpy = jest.spyOn(fs, 'writeFileSync').mockImplementation(() => {});
        atomicWriteFileSync.mockImplementation((_, content) => {
            storedLogs = JSON.parse(content);
        });
    });

    afterEach(() => {
        existsSpy.mockRestore();
        readSpy.mockRestore();
        writeSpy.mockRestore();
    });

    test('keeps enriched snapshot fields after POST then GET', async () => {
        const body = {
            data: {
                rainfall: [{ station: 'A' }, { station: 'B' }],
                wind: [{ station: 'W' }],
                disasters: [{ id: 1 }],
            },
            source: 'real',
            audit: { ok: true },
            reportSeq: 7,
            a3: { requiresHumanReview: true, warningCount: 2, riskLevel: 'HIGH' },
            a2: { source: 'db+web', degraded: true, reason: 'web fallback' },
            topRainfall: [{ name: 'A', value: 91.5 }, { name: 'B', value: 80 }],
            topWind: [{ name: 'W', value: 22.4 }],
        };

        const postRes = mockRes();
        await handler({ method: 'POST', body }, postRes);
        expect(postRes.status).toHaveBeenCalledWith(200);

        const getRes = mockRes();
        await handler({ method: 'GET' }, getRes);
        expect(getRes.status).toHaveBeenCalledWith(200);
        const returned = getRes.json.mock.calls[0][0].logs[0];
        expect(returned).toMatchObject({
            source: 'real',
            reportSeq: 7,
            a3: { requiresHumanReview: true, warningCount: 2, riskLevel: 'HIGH' },
            a2: { source: 'db+web', degraded: true, reason: 'web fallback' },
            topRainfall: [{ name: 'A', value: 91.5 }, { name: 'B', value: 80 }],
            topWind: [{ name: 'W', value: 22.4 }],
            summary: { rainfallCount: 2, windCount: 1, disasterCount: 1 },
        });
    });

    test('accepts legacy POST without enriched fields', async () => {
        const res = mockRes();
        await handler({
            method: 'POST',
            body: {
                data: { rainfall: [], wind: [], disasters: [] },
                source: 'mock',
                audit: {},
            },
        }, res);

        expect(res.status).toHaveBeenCalledWith(200);
        const entry = res.json.mock.calls[0][0].entry;
        expect(entry.summary).toEqual({ rainfallCount: 0, windCount: 0, disasterCount: 0 });
        expect(entry).not.toHaveProperty('reportSeq');
        expect(entry).not.toHaveProperty('a3');
        expect(entry).not.toHaveProperty('a2');
        expect(entry).not.toHaveProperty('topRainfall');
        expect(entry).not.toHaveProperty('topWind');
    });
});
