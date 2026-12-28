// W1：失敗的產報必須由**伺服器端**入帳，不能等瀏覽器回報。
//
// 原本的缺陷鏈：Format Gate 擋下 → 沒有草稿 → `index.js` 的 `if (!draftBody)`
// 開了審核視窗就 `return`，跳過建立 HITL session 的整段 → `reviewSessionId` 恆 null
// → 承辦人按退回只寫一筆沒有卷宗編號的 action-log → 後台查不到。
//
// 這份測試釘住兩件事：
//  (1) 什麼情況算「失敗」——判準是有沒有草稿，不是有沒有錯誤；
//  (2) 卷宗與 runtime 的建立順序、以及 runtime 掛不上時不得把卷宗一起丟掉。
import { describeFailure, isFailedRun, recordFailedRun } from '../lib/failedRunSession';
import { attachWorkflowRuntime, createHitlSession } from '../lib/hitlSessionStore';
import { spawnPythonScript } from '../lib/pythonRunner';

jest.mock('../lib/hitlSessionStore', () => ({
    createHitlSession: jest.fn(),
    attachWorkflowRuntime: jest.fn((args) => ({ id: args.id })),
}));
jest.mock('../lib/pythonRunner', () => ({
    spawnPythonScript: jest.fn(),
}));

const USER = { id: 'u1', username: 'editor', displayName: '承辦人', role: 'editor' };

beforeEach(() => {
    jest.clearAllMocks();
    createHitlSession.mockImplementation((args) => ({
        id: 'HITL-F1', runId: args.runId || 'RUN-AUTO', ...args,
    }));
    spawnPythonScript.mockReturnValue({
        status: 0,
        stdout: JSON.stringify({ threadId: 'TH-F1', status: 'interrupted' }),
        stderr: '',
        error: null,
    });
});

describe('isFailedRun — 判準是「有沒有草稿」', () => {
    test('Format Gate 擋下：流程正常結束（exit 0）但沒有草稿 → 失敗', () => {
        expect(isFailedRun({
            result: { runId: 'RUN-1', stoppedAt: 'format_gate', draftReport: null },
            exitCode: 0,
        })).toBe(true);
    });

    test('A5 產不出內容 → 失敗', () => {
        expect(isFailedRun({
            result: { runId: 'RUN-1', stoppedAt: 'a5', draftReport: { body: '' } },
            exitCode: 0,
        })).toBe(true);
    });

    test('Python 例外／非 0 離開碼：連 result 都沒有 → 失敗', () => {
        expect(isFailedRun({ result: null, exitCode: 1 })).toBe(true);
    });

    test('exit 0 但串流沒回 result → 失敗（不能當成沒事發生）', () => {
        expect(isFailedRun({ result: null, exitCode: 0 })).toBe(true);
    });

    test('有草稿就是成功，即使帶著警示', () => {
        expect(isFailedRun({
            result: {
                runId: 'RUN-1', stoppedAt: 'complete',
                draftReport: { body: '# 處置報告\n內容' },
                requiresHumanConfirmation: true,
            },
            exitCode: 0,
        })).toBe(false);
    });

    test('只有空白字元的草稿不算草稿', () => {
        expect(isFailedRun({
            result: { draftReport: { body: '   \n  ' } }, exitCode: 0,
        })).toBe(true);
    });
});

describe('describeFailure — 承辦人看得懂的原因', () => {
    test('Format Gate：卷宗只記固定代碼，細項留在檢查結果', () => {
        const reason = describeFailure({
            result: {
                stoppedAt: 'format_gate',
                formatGate: { failures: ['觀測時間超過 24 小時', '第捌章缺必填欄位'] },
            },
            exitCode: 0,
        });
        expect(reason).toContain('格式檢查未通過');
        expect(reason).toContain('[FORMAT_GATE_FAILED]');
        expect(reason).not.toContain('觀測時間超過 24 小時');
    });

    test('A5 無回應：講清楚是 AI 服務的問題，不是資料的問題', () => {
        const reason = describeFailure({ result: { stoppedAt: 'a5' }, exitCode: 0 });
        expect(reason).toContain('AI');
    });

    test('非 0 離開碼：stderr 不得進入卷宗', () => {
        const reason = describeFailure({
            result: null, exitCode: 1, stderrTail: 'ModuleNotFoundError: torch',
        });
        expect(reason).toContain('[PIPELINE_FAILED]');
        expect(reason).not.toContain('ModuleNotFoundError');
    });

    test('不把任意人工確認訊息複製為失敗原因', () => {
        const reason = describeFailure({
            result: { stoppedAt: 'format_gate', humanConfirmationReasons: ['看板出動人車為空'] },
            exitCode: 0,
        });
        expect(reason).not.toContain('看板出動人車為空');
    });

    test('長度截斷在 schema 上限內（避免建立卷宗時被 zod 擋掉）', () => {
        const reason = describeFailure({
            result: {
                stoppedAt: 'format_gate',
                formatGate: { failures: Array.from({ length: 500 }, (_, i) => `第 ${i} 項檢查未通過`) },
            },
            exitCode: 0,
        });
        expect(reason.length).toBeLessThanOrEqual(4000);
    });
});

describe('recordFailedRun — 卷宗與 runtime', () => {
    test('建立 failed_run 卷宗，帶失敗原因、不帶任何草稿', () => {
        const recorded = recordFailedRun({
            user: USER,
            runId: 'RUN-1',
            source: 'real',
            failureReason: '報告格式檢查未通過。',
            metadata: { stoppedAt: 'format_gate' },
        });

        expect(recorded.session.id).toBe('HITL-F1');
        const args = createHitlSession.mock.calls[0][0];
        expect(args.reviewType).toBe('failed_run');
        expect(args.failureReason).toContain('格式檢查未通過');
        // 沒有草稿就是沒有草稿——卷宗裡不得出現任何佔位內容，
        // 否則之後分不出「AI 產的」與「系統補的」。
        expect(args.draftReport).toBeNull();
        expect(args.scorecard).toBeNull();
    });

    test('啟動 runtime 並掛回卷宗（沒有 threadId 的卷宗送不出決策）', () => {
        recordFailedRun({ user: USER, runId: 'RUN-1', failureReason: 'x' });

        const [, payload] = spawnPythonScript.mock.calls[0];
        expect(payload.triggerType).toBe('failed_run');
        expect(payload.sessionId).toBe('HITL-F1');
        expect(payload.metadata.failureReason).toContain('[PIPELINE_FAILED]');
        expect(attachWorkflowRuntime).toHaveBeenCalledWith(
            expect.objectContaining({ id: 'HITL-F1' }),
        );
    });

    test('runtime 啟動失敗時，卷宗仍然留著（比整筆消失好）', () => {
        spawnPythonScript.mockReturnValue({
            status: 1, stdout: '', stderr: 'boom', error: null,
        });

        const recorded = recordFailedRun({ user: USER, runId: 'RUN-1', failureReason: 'x' });

        expect(recorded.session.id).toBe('HITL-F1');
        expect(recorded.workflowRuntime).toBeNull();
        expect(createHitlSession).toHaveBeenCalled();
    });

    test('沒有失敗原因就拒絕建立（空白卷宗等於沒有紀錄）', () => {
        expect(recordFailedRun({ user: USER, runId: 'RUN-1', failureReason: '  ' })).toBeNull();
        expect(createHitlSession).not.toHaveBeenCalled();
    });

    test('建立卷宗本身失敗時回 null，不往上拋（不得影響產報回應）', () => {
        createHitlSession.mockImplementation(() => { throw new Error('disk full'); });

        expect(() => recordFailedRun({
            user: USER, runId: 'RUN-1', failureReason: 'x',
        })).not.toThrow();
        expect(recordFailedRun({ user: USER, runId: 'RUN-1', failureReason: 'x' })).toBeNull();
    });
});
