import handler from '../pages/api/report-state';
import { getUserFromRequest } from '../lib/auth';
import { atomicWriteFileSync } from '../lib/atomicWrite';

jest.mock('../lib/atomicWrite', () => ({ atomicWriteFileSync: jest.fn() }));
jest.mock('../lib/auth', () => ({
    getUserFromRequest: jest.fn(),
}));

let mockExists = false;
let mockStoreText = '[]';

jest.mock('fs', () => ({
    existsSync: jest.fn(() => mockExists),
    readFileSync: jest.fn(() => mockStoreText),
}));

function mockRes() {
    const res = {};
    res.status = jest.fn(() => res);
    res.json = jest.fn(() => res);
    return res;
}

describe('/api/report-state', () => {
    beforeEach(() => {
        jest.clearAllMocks();
        mockExists = false;
        mockStoreText = '[]';
        getUserFromRequest.mockReturnValue({ id: 'u1', username: 'editor', role: 'editor' });
    });

    test('requires login', async () => {
        getUserFromRequest.mockReturnValue(null);
        const res = mockRes();
        await handler({ method: 'GET', query: { source: 'real', event: 'default', seq: '1' } }, res);
        expect(res.status).toHaveBeenCalledWith(401);
    });

    test('stores one d-state per source event report seq', async () => {
        const res = mockRes();
        await handler({
            method: 'POST',
            body: {
                source: 'real',
                event: 'typhoon',
                reportSeq: 2,
                runId: 'RUN-2',
                dStateVector: { timestamp: '2026-07-08T10:00:00+08:00', rainfall: { A: 10 } },
            },
        }, res);

        expect(res.status).toHaveBeenCalledWith(200);
        expect(atomicWriteFileSync).toHaveBeenCalledTimes(1);
        const written = JSON.parse(atomicWriteFileSync.mock.calls[0][1]);
        expect(written).toHaveLength(1);
        expect(written[0]).toMatchObject({
            source: 'real',
            event: 'typhoon',
            reportSeq: 2,
            runId: 'RUN-2',
            dStateVector: { timestamp: '2026-07-08T10:00:00+08:00', rainfall: { A: 10 } },
        });
    });

    test('loads a previous d-state by exact seq', async () => {
        mockExists = true;
        mockStoreText = JSON.stringify([
            {
                source: 'real',
                event: 'typhoon',
                reportSeq: 1,
                runId: 'RUN-1',
                updatedAt: '2026-07-08T09:00:00+08:00',
                dStateVector: { timestamp: '2026-07-08T09:00:00+08:00', rainfall: { A: 5 } },
            },
        ]);
        const res = mockRes();
        await handler({ method: 'GET', query: { source: 'real', event: 'typhoon', seq: '1' } }, res);

        expect(res.status).toHaveBeenCalledWith(200);
        expect(res.json.mock.calls[0][0]).toMatchObject({
            ok: true,
            found: true,
            state: {
                source: 'real',
                event: 'typhoon',
                reportSeq: 1,
                dStateVector: { timestamp: '2026-07-08T09:00:00+08:00', rainfall: { A: 5 } },
            },
        });
    });
});
