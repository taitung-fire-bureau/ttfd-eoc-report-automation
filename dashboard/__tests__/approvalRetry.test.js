/**
 * 階段 7 P0-C：核可流程第 7 步失敗後的「部分成功」必須可重試。
 *
 * ## 原本的問題（階段 6 code review H-03）
 *
 * `executeHumanReview` 的順序是 resolveHitlSession → runResume → approve_report。
 * 第 7 步失敗時前兩步已經寫入且**無法回滾**：session 與 runtime 都顯示 approved，
 * `reports.approved_at` 卻是 NULL。承辦人重按一次，會被「本案已審核，不可重複審核」
 * 擋掉——於是那一報永遠卡在「畫面說核可了、資料庫說沒有」的狀態，而且發布閘
 * （正確地）不放行，沒有任何方法把它推完。
 *
 * ## 這份測試守住的三件事
 *
 * 1. 中途失敗是 **fail-closed**：DB 沒有核可 → 那一報不會變成可發布。
 * 2. 失敗停在哪一步要看得出來（`approvalState`），不是只留下一個 resolved。
 * 3. 同一個人、同一個決策的重試可以把它推完，而且**不會重做已經做完的步驟**。
 */
import { executeHumanReview } from '../lib/reviewExecution';
import { markApprovalState, resolveHitlSession } from '../lib/hitlSessionStore';
import { spawnPythonScript } from '../lib/pythonRunner';

jest.mock('../lib/hitlSessionStore', () => ({
    resolveHitlSession: jest.fn(),
    markApprovalState: jest.fn(({ id, state }) => ({ id, approvalState: state })),
}));
jest.mock('../lib/pythonRunner', () => ({ spawnPythonScript: jest.fn() }));

const DRAFT_BODY = '# 處置報告\n\n壹、災情概況\n\n本轄計 12 件。\n';
const USER = { id: 'u1', username: 'reviewer1', role: 'reviewer' };

function baseSession(overrides = {}) {
    return {
        id: 'HITL-1',
        runId: 'RUN-1',
        reviewType: 'human_review',
        status: 'pending',
        draftReport: { body: DRAFT_BODY },
        logicCheck: { numericValidation: { publicationAllowed: true } },
        workflowRuntime: { threadId: 'TH-1', status: 'interrupted' },
        ...overrides,
    };
}

/** 讓 approve_numeric_report.py 的 `check` 成功、`approve` 依參數決定成敗。 */
function mockCli({ approveFails = false } = {}) {
    spawnPythonScript.mockImplementation((script, payload) => {
        if (String(script).includes('approve_numeric_report')) {
            if (payload.action === 'approve' && approveFails) {
                return { status: 1, stdout: '', stderr: '資料庫忙碌', error: null };
            }
            return {
                status: 0,
                stdout: JSON.stringify({ ok: true, action: payload.action, runId: payload.runId }),
                stderr: '',
                error: null,
            };
        }
        return { status: 0, stdout: JSON.stringify({ ok: true }), stderr: '', error: null };
    });
}

beforeEach(() => {
    jest.clearAllMocks();
    resolveHitlSession.mockImplementation(({ id, approvalState }) => baseSession({
        id, status: 'resolved', approvalState,
        review: { decision: 'approved', reviewedBy: USER },
    }));
});

describe('P0-C 核可中途失敗', () => {
    test('第 7 步失敗會往上拋，且 DB 沒有核可（fail-closed）', () => {
        mockCli({ approveFails: true });
        const runResume = jest.fn(() => ({ threadId: 'TH-1', status: 'completed' }));

        expect(() => executeHumanReview({
            session: baseSession(), sessionId: 'HITL-1', decision: 'approved',
            user: USER, notes: '已人工核對數值', runResume,
        })).toThrow();

        // 走到過 runtime，但沒有任何 approve 成功 → 那一報不會變成可發布。
        expect(runResume).toHaveBeenCalledTimes(1);
        const approveCalls = spawnPythonScript.mock.calls.filter(
            ([, payload]) => payload?.action === 'approve',
        );
        expect(approveCalls).toHaveLength(1);
    });

    test('失敗停在哪一步看得出來：session 被標成 runtime_resumed', () => {
        mockCli({ approveFails: true });
        try {
            executeHumanReview({
                session: baseSession(), sessionId: 'HITL-1', decision: 'approved',
                user: USER, notes: '已人工核對數值', runResume: jest.fn(() => ({ status: 'completed' })),
            });
        } catch (e) { /* 預期會拋 */ }

        const states = markApprovalState.mock.calls.map(([args]) => args.state);
        expect(states).toContain('runtime_resumed');
        expect(states).not.toContain('complete');
    });
});

describe('P0-C 重試把卡住的核可推完', () => {
    const stuckSession = () => baseSession({
        status: 'resolved',
        approvalState: 'runtime_resumed',
        review: { decision: 'approved', reviewedBy: USER, reviewedAt: '2026-08-31T10:00:00+08:00' },
    });

    test('重試不會被「本案已審核」擋掉', () => {
        mockCli();
        const result = executeHumanReview({
            session: stuckSession(), sessionId: 'HITL-1', decision: 'approved',
            user: USER, notes: '已人工核對數值', runResume: jest.fn(),
        });
        expect(result.ok).toBe(true);
        expect(result.retried).toBe(true);
    });

    test('重試不重做已完成的步驟（不再 resolve、不再 resume）', () => {
        mockCli();
        const runResume = jest.fn();

        executeHumanReview({
            session: stuckSession(), sessionId: 'HITL-1', decision: 'approved',
            user: USER, notes: '已人工核對數值', runResume,
        });

        expect(resolveHitlSession).not.toHaveBeenCalled();
        expect(runResume).not.toHaveBeenCalled();
    });

    test('停在 session_resolved 的重試會補跑 runtime resume', () => {
        mockCli();
        const runResume = jest.fn(() => ({ status: 'completed' }));

        executeHumanReview({
            session: stuckSession(), sessionId: 'HITL-1', decision: 'approved',
            user: USER, notes: '已人工核對數值', runResume,
        });
        expect(runResume).not.toHaveBeenCalled();

        jest.clearAllMocks();
        mockCli();
        executeHumanReview({
            session: baseSession({
                status: 'resolved',
                approvalState: 'session_resolved',
                review: { decision: 'approved', reviewedBy: USER },
            }),
            sessionId: 'HITL-1', decision: 'approved', user: USER, notes: '已人工核對數值', runResume,
        });
        expect(runResume).toHaveBeenCalledTimes(1);
    });

    test('重試成功後標成 complete', () => {
        mockCli();
        executeHumanReview({
            session: stuckSession(), sessionId: 'HITL-1', decision: 'approved',
            user: USER, notes: '已人工核對數值', runResume: jest.fn(),
        });
        const states = markApprovalState.mock.calls.map(([args]) => args.state);
        expect(states).toContain('complete');
    });
});

describe('P0-C 重試的邊界：不得變成第二次改決策的機會', () => {
    test('換一個決策不算重試，照樣被擋成不可重複審核', () => {
        mockCli();
        const result = executeHumanReview({
            session: baseSession({
                status: 'resolved',
                approvalState: 'runtime_resumed',
                review: { decision: 'approved', reviewedBy: USER },
            }),
            sessionId: 'HITL-1', decision: 'rejected', user: USER, notes: '已人工核對數值', runResume: jest.fn(),
        });
        expect(result.ok).toBe(false);
        expect(result.status).toBe(409);
    });

    test('已經走完（complete）的案子不算重試，不可再送', () => {
        mockCli();
        const result = executeHumanReview({
            session: baseSession({
                status: 'resolved',
                approvalState: 'complete',
                review: { decision: 'approved', reviewedBy: USER },
            }),
            sessionId: 'HITL-1', decision: 'approved', user: USER, notes: '已人工核對數值', runResume: jest.fn(),
        });
        expect(result.ok).toBe(false);
        expect(result.status).toBe(409);
    });
});


test('replacement preflight returns exact edition and does not resolve or resume', () => {
    spawnPythonScript.mockReturnValue({ status: 0, stdout: JSON.stringify({ ok: false,
        reasonCode: 'REPORT_REPLACEMENT_CONFIRMATION', error: '需要確認取代',
        replacement: { runId: 'OLD-1', reportSeq: 1 } }) });
    const resume = jest.fn();
    const result = executeHumanReview({ session: baseSession(), sessionId: 'HITL-1',
        decision: 'approved', user: USER, notes: '已人工核對', runResume: resume });
    expect(result).toMatchObject({ ok: false, status: 409, replacement: { runId: 'OLD-1' } });
    expect(resolveHitlSession).not.toHaveBeenCalled(); expect(resume).not.toHaveBeenCalled();
});

test('replacement acknowledgement reaches both preflight and final ledger write', () => {
    mockCli();
    executeHumanReview({ session: baseSession(), sessionId: 'HITL-1', decision: 'approved',
        user: USER, notes: '已人工核對', replacementRunId: 'OLD-1', runResume: () => ({ status: 'completed' }) });
    const calls = spawnPythonScript.mock.calls.map(([, payload]) => payload);
    expect(calls.filter(p => p.action === 'check' || p.action === 'approve')).toHaveLength(2);
    expect(calls.every(p => p.replacementRunId === 'OLD-1')).toBe(true);
});
