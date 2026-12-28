import handler from '../pages/api/workflow/resume';
import { getUserFromRequest, canResolveHitlSession } from '../lib/auth';
import { getHitlSessionById, resolveHitlSession } from '../lib/hitlSessionStore';
import { spawnPythonScript } from '../lib/pythonRunner';
import { logAction } from '../lib/actionLogger';

// 階段 6 驗收查出：/api/workflow/resume 與 /api/hitl/review 做同一件事、同樣能送
// approved，卻一道守門都沒有、也沒有任何稽核紀錄，而且零測試覆蓋。
// 這份測試把「兩個入口守門一致」釘住，避免旁路復活。

jest.mock('../lib/auth', () => ({
    getUserFromRequest: jest.fn(),
    canResolveHitlSession: jest.fn(),
}));
jest.mock('../lib/hitlSessionStore', () => ({
    markApprovalState: jest.fn(({ id, state }) => ({ id, approvalState: state })),
    getHitlSessionById: jest.fn(),
    resolveHitlSession: jest.fn(),
    attachWorkflowRuntime: jest.fn((args) => ({ id: args.id, status: 'resolved' })),
    attachWorkflowBridgeResult: jest.fn((args) => ({ id: args.id, status: 'resolved' })),
}));
jest.mock('../lib/pythonRunner', () => ({ spawnPythonScript: jest.fn() }));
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
        status: 'pending',
        draftReport: { body: 'x' },
        logicCheck: { numericValidation: { publicationAllowed: true, status: 'passed' } },
        metadata: {},
        scorecard: { verdict: 'PASS', ai_quality_status: 'OK', overall_weighted_score: 0.9 },
        workflowRuntime: { threadId: 'TH-1', status: 'interrupted' },
        ...overrides,
    };
}

function post(body) {
    const res = mockRes();
    return handler({ method: 'POST', headers: {}, socket: {}, body }, res).then(() => res);
}

describe('/api/workflow/resume 守門（階段 6）', () => {
    beforeEach(() => {
        jest.clearAllMocks();
        getUserFromRequest.mockReturnValue({
            id: 'u1', username: 'reviewer1', displayName: '陳同仁', role: 'reviewer',
        });
        canResolveHitlSession.mockReturnValue(true);
        getHitlSessionById.mockReturnValue(baseSession());
        resolveHitlSession.mockImplementation(({ id }) => baseSession({ id, status: 'resolved' }));
        // 依腳本分流：approve_numeric_report.py 的回應協定一定帶 `ok`
        //（缺 ok 會被當成協定錯誤，這是刻意的 fail-closed，不是可以用 `{}` 敷衍的地方）。
        spawnPythonScript.mockImplementation((script) => {
            if (String(script).includes('approve_numeric_report')) {
                return {
                    status: 0,
                    stdout: JSON.stringify({ ok: true, action: 'approve', runId: 'RUN-1' }),
                    stderr: '',
                    error: null,
                };
            }
            return {
                status: 0,
                stdout: JSON.stringify({
                    threadId: 'TH-1', status: 'completed',
                    lastResumeResult: { nextNode: '__end__', humanDecision: 'approved' },
                }),
                stderr: '',
                error: null,
            };
        });
    });

    describe('授權', () => {
        test('未登入回 401 且不 spawn', async () => {
            getUserFromRequest.mockReturnValue(null);
            const res = await post({ threadId: 'TH-1', sessionId: 'HITL-1', decision: 'approved' });
            expect(res.status).toHaveBeenCalledWith(401);
            expect(spawnPythonScript).not.toHaveBeenCalled();
        });

        test('editor（無審核權限）回 403 且不 spawn', async () => {
            getUserFromRequest.mockReturnValue({ id: 'u2', username: 'ed', role: 'editor' });
            canResolveHitlSession.mockReturnValue(false);
            const res = await post({ threadId: 'TH-1', sessionId: 'HITL-1', decision: 'approved' });
            expect(res.status).toHaveBeenCalledWith(403);
            expect(spawnPythonScript).not.toHaveBeenCalled();
        });

        test('授權核可放行並回 200', async () => {
            const res = await post({
                threadId: 'TH-1', sessionId: 'HITL-1', decision: 'approved', notes: '已核對',
            });
            expect(res.status).toHaveBeenCalledWith(200);
            expect(spawnPythonScript).toHaveBeenCalled();
        });
    });

    describe('不得繞過人工核可守門', () => {
        test('缺 sessionId 直接擋——沒有案件就無從守門也無從留紀錄', async () => {
            const res = await post({ threadId: 'TH-1', decision: 'approved' });
            expect(res.status).toHaveBeenCalledWith(400);
            expect(res.json.mock.calls[0][0].error).toContain('sessionId');
            expect(spawnPythonScript).not.toHaveBeenCalled();
        });

        test('數值檢核未通過時核准被擋（與 /api/hitl/review 一致）', async () => {
            getHitlSessionById.mockReturnValue(baseSession({
                logicCheck: { numericValidation: { publicationAllowed: false } },
            }));
            const res = await post({ threadId: 'TH-1', sessionId: 'HITL-1', decision: 'approved' });
            expect(res.status).toHaveBeenCalledWith(409);
            expect(spawnPythonScript).not.toHaveBeenCalled();
        });

        test('缺數值檢核紀錄時核准被擋（fail-closed）', async () => {
            getHitlSessionById.mockReturnValue(baseSession({ logicCheck: {} }));
            const res = await post({ threadId: 'TH-1', sessionId: 'HITL-1', decision: 'approved' });
            expect(res.status).toHaveBeenCalledWith(409);
            expect(res.json.mock.calls[0][0].error).toContain('沒有數值檢核紀錄');
        });

        test('Agent B FAIL 未附理由時核准被擋', async () => {
            getHitlSessionById.mockReturnValue(baseSession({
                scorecard: { verdict: 'FAIL', overall_weighted_score: 0.3 },
            }));
            const res = await post({ threadId: 'TH-1', sessionId: 'HITL-1', decision: 'approved' });
            expect(res.status).toHaveBeenCalledWith(400);
            expect(spawnPythonScript).not.toHaveBeenCalled();
        });

        test('human_review 的人工修改被擋（階段 5 規則在此同樣生效）', async () => {
            const res = await post({
                threadId: 'TH-1', sessionId: 'HITL-1',
                decision: 'modified', modifiedReport: '改過的內容',
            });
            expect(res.status).toHaveBeenCalledWith(409);
            expect(spawnPythonScript).not.toHaveBeenCalled();
        });

        test('threadId 與案件的工作流不符時拒絕', async () => {
            const res = await post({
                threadId: 'TH-OTHER', sessionId: 'HITL-1', decision: 'approved',
            });
            expect(res.status).toHaveBeenCalledWith(400);
            expect(res.json.mock.calls[0][0].error).toContain('不符');
            expect(spawnPythonScript).not.toHaveBeenCalled();
        });
    });

    describe('重複核可與終態保護', () => {
        test('已審核的案件不可再送決策', async () => {
            getHitlSessionById.mockReturnValue(baseSession({
                status: 'resolved',
                review: { decision: 'approved', reviewedBy: { displayName: '陳同仁' } },
            }));
            const res = await post({ threadId: 'TH-1', sessionId: 'HITL-1', decision: 'approved' });
            expect(res.status).toHaveBeenCalledWith(409);
            expect(spawnPythonScript).not.toHaveBeenCalled();
        });

        test('runtime completed 不可再 resume（不必等 Python 端才擋）', async () => {
            getHitlSessionById.mockReturnValue(baseSession({
                workflowRuntime: { threadId: 'TH-1', status: 'completed' },
            }));
            const res = await post({ threadId: 'TH-1', sessionId: 'HITL-1', decision: 'approved' });
            expect(res.status).toHaveBeenCalledWith(409);
            expect(spawnPythonScript).not.toHaveBeenCalled();
        });

        test('runtime error 不可再 resume', async () => {
            getHitlSessionById.mockReturnValue(baseSession({
                workflowRuntime: { threadId: 'TH-1', status: 'error' },
            }));
            const res = await post({ threadId: 'TH-1', sessionId: 'HITL-1', decision: 'approved' });
            expect(res.status).toHaveBeenCalledWith(409);
            expect(spawnPythonScript).not.toHaveBeenCalled();
        });
    });

    describe('稽核紀錄', () => {
        test('決策成功後記錄操作者、角色、run_id、前後狀態與理由', async () => {
            await post({
                threadId: 'TH-1', sessionId: 'HITL-1', decision: 'approved',
                notes: '已核對看板來源列',
            });

            expect(logAction).toHaveBeenCalledTimes(1);
            const entry = logAction.mock.calls[0][0];
            expect(entry.user.username).toBe('reviewer1');
            expect(entry.user.role).toBe('reviewer');
            expect(entry.details.runId).toBe('RUN-1');
            expect(entry.details.reason).toBe('已核對看板來源列');
            expect(entry.details.statusBefore).toBe('pending');
            expect(entry.details.runtimeStatusBefore).toBe('interrupted');
            expect(entry.details.runtimeStatusAfter).toBe('completed');
        });

        test('被守門擋下時不留成功紀錄，也不 resolve 案件', async () => {
            getHitlSessionById.mockReturnValue(baseSession({ logicCheck: {} }));
            await post({ threadId: 'TH-1', sessionId: 'HITL-1', decision: 'approved' });

            expect(logAction).not.toHaveBeenCalled();
            expect(resolveHitlSession).not.toHaveBeenCalled();
        });

        test('決策會寫進 session（原本完全沒有，歷史查不到誰審的）', async () => {
            await post({
                threadId: 'TH-1', sessionId: 'HITL-1', decision: 'rejected', notes: '資料有誤',
            });
            expect(resolveHitlSession).toHaveBeenCalledWith(expect.objectContaining({
                id: 'HITL-1',
                decision: 'rejected',
                notes: '資料有誤',
            }));
        });
    });

    describe('要求修正', () => {
        test('帶理由可送出', async () => {
            const res = await post({
                threadId: 'TH-1', sessionId: 'HITL-1',
                decision: 'changes_requested', notes: '第捌章收容人數請訂正',
            });
            expect(res.status).toHaveBeenCalledWith(200);
        });

        test('沒寫理由被擋', async () => {
            const res = await post({
                threadId: 'TH-1', sessionId: 'HITL-1', decision: 'changes_requested',
            });
            expect(res.status).toHaveBeenCalledWith(400);
            expect(spawnPythonScript).not.toHaveBeenCalled();
        });
    });
});
