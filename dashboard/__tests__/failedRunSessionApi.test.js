// `POST /api/hitl/sessions` 對三種 reviewType 的把關（W1）。
//
// 打**真的 handler**、送**真的 request 形狀**——階段 8 的教訓是繞過真 API 形狀的
// 整合測試驗不出欄位有沒有真的接上（M-03：`source` 掉在 top-level 沒帶進 metadata）。
import handler from '../pages/api/hitl/sessions';
import { getUserFromRequest } from '../lib/auth';
import { createHitlSession } from '../lib/hitlSessionStore';
import { spawnPythonScript } from '../lib/pythonRunner';

jest.mock('../lib/auth', () => ({
    getUserFromRequest: jest.fn(),
    canCreateHitlSession: jest.fn(() => true),
    canViewHitlSessionList: jest.fn(() => true),
    canViewHitlSessionDetail: jest.fn(() => true),
}));
jest.mock('../lib/hitlSessionStore', () => ({
    createHitlSession: jest.fn(),
    queryHitlSessions: jest.fn(() => []),
    getHitlSessionById: jest.fn(),
    attachWorkflowRuntime: jest.fn((args) => ({ id: args.id })),
}));
jest.mock('../lib/pythonRunner', () => ({
    spawnPythonScript: jest.fn(),
}));

function mockRes() {
    const res = {};
    res.statusCode = null;
    res.body = null;
    res.status = jest.fn((code) => { res.statusCode = code; return res; });
    res.json = jest.fn((body) => { res.body = body; return res; });
    return res;
}

async function post(body) {
    const res = mockRes();
    await handler({ method: 'POST', body, headers: {}, query: {} }, res);
    return res;
}

const FAILURE = '報告格式檢查未通過，流程在產生草稿前停止。\n- 觀測時間超過 24 小時';

beforeEach(() => {
    jest.clearAllMocks();
    getUserFromRequest.mockReturnValue({
        id: 'u1', username: 'editor', displayName: '承辦人', role: 'editor',
    });
    createHitlSession.mockImplementation((args) => ({
        id: 'HITL-1', runId: args.runId || 'RUN-1', ...args,
    }));
    spawnPythonScript.mockReturnValue({
        status: 0,
        stdout: JSON.stringify({ threadId: 'TH-1', status: 'interrupted' }),
        stderr: '',
        error: null,
    });
});

describe('failed_run：沒有草稿，但必須有失敗原因', () => {
    test('帶失敗原因就建得起來（不要求 draftReport）', async () => {
        const res = await post({
            runId: 'RUN-F1',
            source: 'real',
            reviewType: 'failed_run',
            failureReason: FAILURE,
        });

        expect(res.statusCode).toBe(200);
        expect(res.body.success).toBe(true);
        const args = createHitlSession.mock.calls[0][0];
        expect(args.reviewType).toBe('failed_run');
        expect(args.failureReason).toBe(FAILURE);
    });

    test('缺失敗原因回 400——空白卷宗等於沒有紀錄', async () => {
        const res = await post({
            runId: 'RUN-F1', reviewType: 'failed_run', failureReason: '   ',
        });

        expect(res.statusCode).toBe(400);
        expect(res.body.error).toContain('failureReason');
        expect(createHitlSession).not.toHaveBeenCalled();
    });

    test('失敗原因有進 workflow metadata（runtime 才知道這是什麼案子）', async () => {
        await post({ runId: 'RUN-F1', reviewType: 'failed_run', failureReason: FAILURE });

        const [, payload] = spawnPythonScript.mock.calls[0];
        expect(payload.triggerType).toBe('failed_run');
        expect(payload.metadata.failureReason).toBe(FAILURE);
    });
});

describe('其餘型別的既有行為不變', () => {
    test('human_review 缺 draftReport 仍回 400', async () => {
        const res = await post({ runId: 'RUN-1', reviewType: 'human_review' });

        expect(res.statusCode).toBe(400);
        expect(res.body.error).toBe('Missing draftReport');
    });

    test('human_review 有草稿照常建立', async () => {
        const res = await post({
            runId: 'RUN-1',
            reviewType: 'human_review',
            draftReport: { body: '# 處置報告' },
        });

        expect(res.statusCode).toBe(200);
        expect(createHitlSession.mock.calls[0][0].failureReason).toBeUndefined();
    });
});

describe('未知 reviewType 一律拒絕（W1）', () => {
    // 修復前 reviewType 是任意字串，未知值會在 reviewGuards 落到 human_review 分支，
    // 等於拿到完整審核權限（含核准）。白名單擋在建立的那一刻。
    test.each(['unknown', 'failed-run', 'admin_override'])('reviewType=%p 回 400', async (reviewType) => {
        const res = await post({
            runId: 'RUN-1', reviewType, draftReport: { body: 'x' }, failureReason: FAILURE,
        });

        expect(res.statusCode).toBe(400);
        expect(createHitlSession).not.toHaveBeenCalled();
    });
});
