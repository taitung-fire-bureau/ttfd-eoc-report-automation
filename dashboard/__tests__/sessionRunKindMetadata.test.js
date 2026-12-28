// `POST /api/hitl/sessions` 必須把 top-level `source` 帶進 workflow metadata
// （階段 8 code review M-03）。
//
// 首頁把 `source`（'real' / 'mock'）放在 request 的 top level。過去它只被存進
// session，建立 workflow metadata 時沒有帶上——而成效量測正是從 metadata 讀它來分
// 「正式實戰／模擬演練」。少了這一行，所有走人工審核入口的 run 都會被分到 `unknown`，
// 實戰次數少算。
//
// 這份測試刻意打**真的 handler**、用**真的 request 形狀**。原本的 Python 端整合測試
// 直接把 source 塞進 metadata，繞過了真 API 的資料形狀，所以那個缺口測不出來。
import handler from '../pages/api/hitl/sessions';
import { getUserFromRequest } from '../lib/auth';
import { createHitlSession } from '../lib/hitlSessionStore';
import { spawnPythonScript } from '../lib/pythonRunner';

jest.mock('../lib/auth', () => ({
    getUserFromRequest: jest.fn(),
    canCreateHitlSession: jest.fn(() => true),
    canListHitlSessions: jest.fn(() => true),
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

function startedMetadata() {
    // runWorkflowStart 走 spawnPythonScript(scriptPath, payload)
    const call = spawnPythonScript.mock.calls.find(([, payload]) => payload?.metadata);
    return call?.[1]?.metadata ?? null;
}

beforeEach(() => {
    jest.clearAllMocks();
    getUserFromRequest.mockReturnValue({
        id: 'u1', username: 'editor', displayName: '承辦人', role: 'editor',
    });
    createHitlSession.mockImplementation((args) => ({
        id: 'HITL-1', runId: args.runId || 'RUN-1', ...args,
    }));
    spawnPythonScript.mockReturnValue({
        status: 0, stdout: JSON.stringify({ threadId: 'T-1', status: 'interrupted' }),
        stderr: '', error: null,
    });
});

test('top-level source 會進 workflow metadata（正式實戰不得被分成 unknown）', async () => {
    const res = mockRes();
    await handler({
        method: 'POST',
        body: {
            runId: 'RUN-1',
            source: 'real',
            draftReport: { body: '草稿' },
            metadata: { event: '測試颱風', reportSeq: 1 },
        },
    }, res);

    expect(startedMetadata()).toMatchObject({ source: 'real' });
});

test('模擬資料的 source 同樣會傳下去', async () => {
    const res = mockRes();
    await handler({
        method: 'POST',
        body: { runId: 'RUN-2', source: 'mock', draftReport: { body: '草稿' } },
    }, res);

    expect(startedMetadata()).toMatchObject({ source: 'mock' });
});

test('metadata.source 明確給值時優先於 top-level', async () => {
    const res = mockRes();
    await handler({
        method: 'POST',
        body: {
            runId: 'RUN-3',
            source: 'real',
            draftReport: { body: '草稿' },
            metadata: { source: 'drill' },
        },
    }, res);

    expect(startedMetadata()).toMatchObject({ source: 'drill' });
});

test('沒有 source 時不得憑空編一個（留 undefined，由 Python 端判成 unknown）', async () => {
    const res = mockRes();
    await handler({
        method: 'POST',
        body: { runId: 'RUN-4', draftReport: { body: '草稿' } },
    }, res);

    expect(startedMetadata()?.source).toBeUndefined();
});
