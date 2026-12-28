import handler from '../pages/api/hitl/review';
import { getUserFromRequest, canResolveHitlSession } from '../lib/auth';
import {
    getHitlSessionById,
    resolveHitlSession,
} from '../lib/hitlSessionStore';
import { spawnPythonScript } from '../lib/pythonRunner';
import { logAction } from '../lib/actionLogger';

jest.mock('../lib/auth', () => ({
    getUserFromRequest: jest.fn(),
    canResolveHitlSession: jest.fn(),
}));
jest.mock('../lib/hitlSessionStore', () => ({
    getHitlSessionById: jest.fn(),
    resolveHitlSession: jest.fn(),
    attachLastResumeSummary: jest.fn((args) => ({ id: args.id })),
    attachWorkflowRuntime: jest.fn((args) => ({ id: args.id })),
}));
jest.mock('../lib/pythonRunner', () => ({
    spawnPythonScript: jest.fn(),
}));
jest.mock('../lib/actionLogger', () => ({
    logAction: jest.fn(),
    ActionTypes: { REVIEW: 'REVIEW', PUBLISH: 'PUBLISH' },
}));

function mockRes() {
    const res = {};
    res.status = jest.fn(() => res);
    res.json = jest.fn(() => res);
    return res;
}

function baseSession(overrides = {}) {
    return {
        id: 'HITL-1',
        runId: 'RUN-1',
        reviewType: 'human_review',
        draftReport: { body: 'x' },
        logicCheck: {},
        metadata: {},
        scorecard: null,
        workflowRuntime: null,
        ...overrides,
    };
}

// DEVLOG-061 階段 5 驗收（2026-08-30）：review.js 的數值檢核守門原本 fail-open——
// session 缺 numericValidation 就整組跳過三道守門，照樣核准。這份測試把 fail-closed
// 的行為釘住，避免退化回去。
describe('/api/hitl/review numeric validation guard', () => {
    beforeEach(() => {
        jest.clearAllMocks();
        getUserFromRequest.mockReturnValue({ id: 'u1', username: 'reviewer', role: 'reviewer' });
        canResolveHitlSession.mockReturnValue(true);
        spawnPythonScript.mockImplementation((scriptPath) => {
            if (String(scriptPath).includes('approve_numeric_report.py')) {
                return { status: 0, stdout: '{"ok":true}', stderr: '', error: null };
            }
            return { status: 0, stdout: '{}', stderr: '', error: null };
        });
        resolveHitlSession.mockImplementation(({ id }) => baseSession({ id }));
    });

    function post(body) {
        return handler({ method: 'POST', headers: {}, socket: {}, body }, mockRes());
    }

    test('missing numericValidation blocks approval (fail-closed)', async () => {
        getHitlSessionById.mockReturnValue(baseSession());
        const res = await post({ sessionId: 'HITL-1', decision: 'approved', notes: '確認' });
        expect(res.status).toHaveBeenCalledWith(409);
        expect(res.json.mock.calls[0][0].error).toContain('沒有數值檢核紀錄');
    });

    test('numericValidation.publicationAllowed=false blocks approval', async () => {
        getHitlSessionById.mockReturnValue(baseSession({
            logicCheck: { numericValidation: { publicationAllowed: false, status: 'blocked' } },
        }));
        const res = await post({ sessionId: 'HITL-1', decision: 'approved', notes: '確認' });
        expect(res.status).toHaveBeenCalledWith(409);
        expect(res.json.mock.calls[0][0].error).toContain('禁止發布');
    });

    test('numericValidation.publicationAllowed=true passes the numeric guard', async () => {
        // 沒有 workflowRuntime.threadId，所以最終會落在別的 400（Session has no
        // workflow runtime threadId），但關鍵是：不是被數值守門擋下的 409。
        getHitlSessionById.mockReturnValue(baseSession({
            logicCheck: { numericValidation: { publicationAllowed: true, status: 'passed' } },
        }));
        const res = await post({ sessionId: 'HITL-1', decision: 'approved', notes: '確認' });
        expect(res.status).not.toHaveBeenCalledWith(409);
        expect(res.status).toHaveBeenCalledWith(400);
        expect(res.json.mock.calls[0][0].error).toContain('threadId');
        // 通過守門後，DB 層 ledger 二次驗證（action=check）必須真的被呼叫。
        expect(spawnPythonScript).toHaveBeenCalledWith(
            expect.stringContaining('approve_numeric_report.py'),
            expect.objectContaining({ action: 'check' }),
        );
    });

    test('modified decision is blocked for human_review even without numericValidation', async () => {
        getHitlSessionById.mockReturnValue(baseSession());
        const res = await post({
            sessionId: 'HITL-1', decision: 'modified', modifiedReport: '新內容',
        });
        expect(res.status).toHaveBeenCalledWith(409);
        expect(res.json.mock.calls[0][0].error).toContain('人工修改');
    });

    test('modified decision is blocked when numericValidation is present', async () => {
        getHitlSessionById.mockReturnValue(baseSession({
            logicCheck: { numericValidation: { publicationAllowed: true, status: 'passed' } },
        }));
        const res = await post({
            sessionId: 'HITL-1', decision: 'modified', modifiedReport: '新內容',
        });
        expect(res.status).toHaveBeenCalledWith(409);
    });

    test('hard_gate review type is not subject to the numeric guard', async () => {
        // hard_gate 審核發生在 A3／Format Gate 階段，value_source_gate 還沒跑，
        // 本來就不會有 numericValidation——這不該被本道守門擋下。
        getHitlSessionById.mockReturnValue(baseSession({ reviewType: 'hard_gate' }));
        resolveHitlSession.mockImplementation(({ id }) =>
            baseSession({ id, reviewType: 'hard_gate' }));
        const res = await post({ sessionId: 'HITL-1', decision: 'approved', notes: '確認' });
        expect(res.status).not.toHaveBeenCalledWith(409);
        expect(res.status).toHaveBeenCalledWith(400);
        expect(res.json.mock.calls[0][0].error).toContain('threadId');
    });

    test('ledger double-check failure surfaces as 500, does not silently approve', async () => {
        getHitlSessionById.mockReturnValue(baseSession({
            logicCheck: { numericValidation: { publicationAllowed: true, status: 'passed' } },
        }));
        spawnPythonScript.mockImplementation((scriptPath) => {
            if (String(scriptPath).includes('approve_numeric_report.py')) {
                return { status: 1, stdout: '', stderr: 'ledger mismatch', error: null };
            }
            return { status: 0, stdout: '{}', stderr: '', error: null };
        });
        const res = await post({ sessionId: 'HITL-1', decision: 'approved', notes: '確認' });
        expect(res.status).toHaveBeenCalledWith(500);
        expect(logAction).not.toHaveBeenCalledWith(
            expect.objectContaining({ action: 'PUBLISH' }),
        );
    });
});
