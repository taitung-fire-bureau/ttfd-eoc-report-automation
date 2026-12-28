import resumeHandler from '../pages/api/workflow/resume';
import reviewHandler from '../pages/api/hitl/review';
import { getUserFromRequest, canResolveHitlSession } from '../lib/auth';
import { getHitlSessionById, resolveHitlSession } from '../lib/hitlSessionStore';
import { spawnPythonScript } from '../lib/pythonRunner';

// 階段 6 code review H-02：
//
// `/api/workflow/resume` 與 `/api/hitl/review` 是同一件事的兩個入口。階段 6 讓它們
// 共用了 `reviewGuards`，但**只共用了守門**——resume 這條少了兩步：
//
//   1. 核可前查目前 DB 的 validation_status / publication_blocked（fail-closed）
//   2. 核可後呼叫 approve_report() 把核可寫進 DB
//
// 後果：從 resume 核可，session 變 approved、稽核帳本留下 final_approval，
// 但 `reports.approved_at` 永遠是 NULL——一筆與資料庫真實狀態不符的「最終核可」。
// 而且它只信建立 session 當下的數值檢核快照，DB 之後被標 blocked 也照樣放行。
//
// 這份測試用**同一組情境跑兩個入口**：兩邊行為必須一致。只測其中一個，就是
// 當初漏掉這個旁路的原因。

jest.mock('../lib/auth', () => ({
    getUserFromRequest: jest.fn(),
    canResolveHitlSession: jest.fn(),
}));
jest.mock('../lib/hitlSessionStore', () => ({
    markApprovalState: jest.fn(({ id, state }) => ({ id, approvalState: state })),
    getHitlSessionById: jest.fn(),
    resolveHitlSession: jest.fn(),
    attachLastResumeSummary: jest.fn((args) => ({ id: args.id, status: 'resolved' })),
    attachWorkflowRuntime: jest.fn((args) => ({ id: args.id, status: 'resolved' })),
    attachWorkflowBridgeResult: jest.fn((args) => ({ id: args.id, status: 'resolved' })),
}));
jest.mock('../lib/pythonRunner', () => ({ spawnPythonScript: jest.fn() }));
jest.mock('../lib/actionLogger', () => ({
    logAction: jest.fn(),
    ActionTypes: { REVIEW: 'REVIEW', PUBLISH: 'PUBLISH' },
}));

const DRAFT_BODY = '# 處置報告\n\n壹、災情概況\n\n本轄計 12 件。\n';
const THREAD_ID = 'thread-1';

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
        status: 'pending',
        reviewType: 'human_review',
        draftReport: { body: DRAFT_BODY },
        logicCheck: { numericValidation: { publicationAllowed: true, status: 'passed' } },
        metadata: {},
        scorecard: null,
        workflowRuntime: { threadId: THREAD_ID, status: 'awaiting_review' },
        ...overrides,
    };
}

/** 兩個入口的請求 body 形狀不同，其餘一律共用。 */
const ENTRYPOINTS = [
    [
        '/api/hitl/review',
        reviewHandler,
        (body) => ({ sessionId: 'HITL-1', ...body }),
    ],
    [
        '/api/workflow/resume',
        resumeHandler,
        (body) => ({ sessionId: 'HITL-1', threadId: THREAD_ID, ...body }),
    ],
];

function ledgerCalls(action) {
    return spawnPythonScript.mock.calls.filter(
        ([script, payload]) => String(script).includes('approve_numeric_report.py')
            && payload?.action === action,
    );
}

describe('兩個審核入口的核可流程必須一致（H-02）', () => {
    beforeEach(() => {
        jest.clearAllMocks();
        getUserFromRequest.mockReturnValue({ id: 'u1', username: 'reviewer1', role: 'reviewer' });
        canResolveHitlSession.mockReturnValue(true);
        getHitlSessionById.mockImplementation(() => baseSession());
        resolveHitlSession.mockImplementation(({ id, decision }) =>
            baseSession({ id, status: 'resolved', review: { decision } }));
        spawnPythonScript.mockImplementation((script) => {
            if (String(script).includes('approve_numeric_report.py')) {
                return {
                    status: 0,
                    stdout: JSON.stringify({
                        ok: true, action: 'approve', runId: 'RUN-1',
                        contentSha256: 'd'.repeat(64), approvedVersion: 1,
                    }),
                    stderr: '', error: null,
                };
            }
            if (String(script).includes('workflow_resume.py')) {
                return {
                    status: 0,
                    stdout: JSON.stringify({
                        threadId: THREAD_ID, status: 'completed',
                        lastResumeResult: { nextNode: 'END' },
                    }),
                    stderr: '', error: null,
                };
            }
            return { status: 0, stdout: JSON.stringify({ ok: true }), stderr: '', error: null };
        });
    });

    describe.each(ENTRYPOINTS)('%s', (_name, handler, makeBody) => {
        async function post(body) {
            const res = mockRes();
            await handler(
                { method: 'POST', headers: {}, socket: {}, body: makeBody(body) },
                res,
            );
            return res;
        }

        test('核可時會先查 DB 現況（action=check），不能只信 session 快照', async () => {
            await post({ decision: 'approved', notes: '確認無誤' });

            expect(ledgerCalls('check')).toHaveLength(1);
            expect(ledgerCalls('check')[0][1]).toMatchObject({ runId: 'RUN-1' });
        });

        test('DB 現況查出已被阻擋時回 500，且不寫入核可', async () => {
            spawnPythonScript.mockImplementation((script, payload) => {
                if (String(script).includes('approve_numeric_report.py')
                    && payload.action === 'check') {
                    return {
                        status: 1, stdout: '',
                        stderr: 'numeric validation has not passed; publication is blocked',
                        error: null,
                    };
                }
                return { status: 0, stdout: JSON.stringify({ ok: true }), stderr: '', error: null };
            });

            const res = await post({ decision: 'approved', notes: '確認無誤' });

            expect(res.status).toHaveBeenCalledWith(500);
            expect(ledgerCalls('approve')).toHaveLength(0);
            // 關鍵：DB 說不行的時候，session 不可以先被標成已審核。
            expect(resolveHitlSession).not.toHaveBeenCalled();
        });

        test('核可成功後會寫入 DB（action=approve），且帶上被核可的內容', async () => {
            await post({ decision: 'approved', notes: '確認無誤' });

            const approves = ledgerCalls('approve');
            expect(approves).toHaveLength(1);
            // H-01：核可要綁定一份具體的 bytes，不能只寫「這報被核可了」。
            expect(approves[0][1].content).toBe(DRAFT_BODY);
            expect(approves[0][1].actor).toBe('reviewer1');
        });

        test('退回（rejected）不寫核可，也不查 DB 發布條件', async () => {
            await post({ decision: 'rejected', notes: '請補充' });

            expect(ledgerCalls('check')).toHaveLength(0);
            expect(ledgerCalls('approve')).toHaveLength(0);
        });

        test('數值檢核未通過的 session 一律擋在 409（fail-closed）', async () => {
            getHitlSessionById.mockReturnValue(baseSession({
                logicCheck: { numericValidation: { publicationAllowed: false, status: 'blocked' } },
            }));

            const res = await post({ decision: 'approved', notes: '確認' });

            expect(res.status).toHaveBeenCalledWith(409);
            expect(ledgerCalls('approve')).toHaveLength(0);
        });

        test('缺數值檢核紀錄同樣擋在 409（不是「沒有業務數值可驗」）', async () => {
            getHitlSessionById.mockReturnValue(baseSession({ logicCheck: {} }));

            const res = await post({ decision: 'approved', notes: '確認' });

            expect(res.status).toHaveBeenCalledWith(409);
            expect(resolveHitlSession).not.toHaveBeenCalled();
        });

        test('已審核過的 session 不可重複核可', async () => {
            getHitlSessionById.mockReturnValue(baseSession({
                status: 'resolved', review: { decision: 'approved' },
            }));

            const res = await post({ decision: 'approved', notes: '再核一次' });

            expect(res.status).toHaveBeenCalledWith(409);
            expect(ledgerCalls('approve')).toHaveLength(0);
        });

        test('runtime 已 completed 的 session 不可再送決策', async () => {
            getHitlSessionById.mockReturnValue(baseSession({
                workflowRuntime: { threadId: THREAD_ID, status: 'completed' },
            }));

            const res = await post({ decision: 'approved', notes: '確認' });

            expect(res.status).toHaveBeenCalledWith(409);
        });

        test('modified 在 human_review 一律被拒（階段 5 政策）', async () => {
            const res = await post({ decision: 'modified', modifiedReport: '改過的內容' });

            expect(res.status).toHaveBeenCalledWith(409);
            expect(ledgerCalls('approve')).toHaveLength(0);
        });

        test('approved 夾帶 modifiedReport 也要被拒——不能用新欄位繞過人工修改政策', async () => {
            // 核可綁定內容（H-01）上線後，這個組合原本會把人工改過的字串綁成
            // 核可版本，等於整條「人工修改一律拒絕」被一個欄位繞過去。
            const res = await post({
                decision: 'approved', notes: '確認', modifiedReport: '我自己改過的版本',
            });

            expect(res.status).toHaveBeenCalledWith(409);
            expect(res.json.mock.calls[0][0].error).toContain('人工修改');
            expect(ledgerCalls('approve')).toHaveLength(0);
            expect(resolveHitlSession).not.toHaveBeenCalled();
        });

        test('changes_requested 沒寫理由要被擋', async () => {
            const res = await post({ decision: 'changes_requested', notes: '  ' });

            expect(res.status).toHaveBeenCalledWith(400);
        });

        test('找不到草稿內容時不得核可（沒有內容可綁的核可發不出去）', async () => {
            getHitlSessionById.mockReturnValue(baseSession({ draftReport: null }));

            const res = await post({ decision: 'approved', notes: '確認' });

            expect(res.status).toHaveBeenCalledWith(409);
            expect(res.json.mock.calls[0][0].error).toContain('報告內容');
            expect(ledgerCalls('approve')).toHaveLength(0);
            expect(resolveHitlSession).not.toHaveBeenCalled();
        });
    });
});

describe('/api/workflow/resume 專屬守門', () => {
    beforeEach(() => {
        jest.clearAllMocks();
        getUserFromRequest.mockReturnValue({ id: 'u1', username: 'reviewer1', role: 'reviewer' });
        canResolveHitlSession.mockReturnValue(true);
        getHitlSessionById.mockImplementation(() => baseSession());
        spawnPythonScript.mockReturnValue({ status: 0, stdout: JSON.stringify({ ok: true }), stderr: '', error: null });
    });

    test('缺 sessionId 一律拒絕——沒有 session 就無從守門也無從留紀錄', async () => {
        const res = mockRes();
        await resumeHandler({
            method: 'POST', headers: {}, socket: {},
            body: { threadId: THREAD_ID, decision: 'approved' },
        }, res);

        expect(res.status).toHaveBeenCalledWith(400);
        expect(res.json.mock.calls[0][0].error).toContain('sessionId');
    });

    test('threadId 與 session 的工作流不符時拒絕', async () => {
        const res = mockRes();
        await resumeHandler({
            method: 'POST', headers: {}, socket: {},
            body: { sessionId: 'HITL-1', threadId: 'other-thread', decision: 'approved' },
        }, res);

        expect(res.status).toHaveBeenCalledWith(400);
        expect(res.json.mock.calls[0][0].error).toContain('不符');
    });

    test('沒有核可權限（editor）回 403', async () => {
        canResolveHitlSession.mockReturnValue(false);
        const res = mockRes();
        await resumeHandler({
            method: 'POST', headers: {}, socket: {},
            body: { sessionId: 'HITL-1', threadId: THREAD_ID, decision: 'approved' },
        }, res);

        expect(res.status).toHaveBeenCalledWith(403);
    });
});
