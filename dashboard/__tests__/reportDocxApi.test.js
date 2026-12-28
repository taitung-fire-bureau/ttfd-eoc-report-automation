import { EventEmitter } from 'events';

import { spawn } from 'child_process';
import handler from '../pages/api/report-docx';
import { canPublishReport, getUserFromRequest } from '../lib/auth';
import { spawnPythonScript } from '../lib/pythonRunner';

// 這份測試守的是 render 子程序的**契約**（餵什麼給 board_query.py、壞輸出怎麼處理）。
//
// 階段 6 之前它還兼守權限，用的是 `canCreateHitlSession`（含 editor）——那正是驗收
// 查出的旁路：不能核可報告的人可以匯出正式格式公文。權限與發布閘的行為已改由
// `reportDocxPublicationGate.test.js` 完整覆蓋，本檔把發布閘 mock 成放行，
// 專心測 render 這一段，兩者不重疊。

jest.mock('child_process', () => ({ spawn: jest.fn() }));
jest.mock('../lib/auth', () => ({
    getUserFromRequest: jest.fn(),
    canPublishReport: jest.fn(),
}));
jest.mock('../lib/pythonRunner', () => ({ spawnPythonScript: jest.fn() }));
jest.mock('../lib/actionLogger', () => ({
    logAction: jest.fn(),
    ActionTypes: { PUBLISH: 'PUBLISH' },
}));

function makeFakeChild() {
    const child = new EventEmitter();
    child.stdout = new EventEmitter();
    child.stdout.setEncoding = jest.fn();
    child.stderr = new EventEmitter();
    child.stderr.setEncoding = jest.fn();
    child.stdin = Object.assign(new EventEmitter(), { write: jest.fn(), end: jest.fn() });
    child.kill = jest.fn();
    return child;
}

function mockRes() {
    const res = {};
    res.status = jest.fn(() => res);
    res.json = jest.fn(() => res);
    return res;
}

async function runSpawned(req, stdout, status = 0) {
    const child = makeFakeChild();
    spawn.mockReturnValue(child);
    const res = mockRes();
    const promise = handler(req, res);
    // 讓 handler 先跑完（同步的）發布閘，再回應 render 子程序
    await Promise.resolve();
    await Promise.resolve();
    child.stdout.emit('data', stdout);
    child.emit('close', status);
    await promise;
    return { child, res };
}

const GATE_SHA = 'a'.repeat(64);
const DOCX_PATH = 'C:\\tmp\\report.docx';

describe('/api/report-docx render 契約', () => {
    const OLD_PYTHON = process.env.PYTHON;

    beforeEach(() => {
        jest.clearAllMocks();
        process.env.PYTHON = 'python';
        getUserFromRequest.mockReturnValue({
            id: 'u1', username: 'reviewer1', role: 'reviewer',
        });
        canPublishReport.mockReturnValue(true);
        // 發布閘一律放行——本檔不測發布閘。
        // code review M-01 之後，Node 端會逐欄比對 action / runId / contentSha256，
        // 所以這個 mock 也必須回一份符合協定的回應（回應形狀本身由
        // `publicationGate.test.js` 專門測）。
        spawnPythonScript.mockImplementation((_script, payload) => ({
            status: 0,
            stdout: JSON.stringify({
                ok: true,
                action: payload.action,
                runId: payload.runId,
                publishable: true,
                contentSha256: GATE_SHA,
                approvedVersion: 1,
            }),
            stderr: '',
            error: null,
        }));
    });

    afterAll(() => {
        if (OLD_PYTHON === undefined) delete process.env.PYTHON;
        else process.env.PYTHON = OLD_PYTHON;
    });

    test('returns 401 when unauthenticated', async () => {
        getUserFromRequest.mockReturnValue(null);
        const res = mockRes();

        await handler({ method: 'POST', headers: {}, socket: {}, body: { md: '# report' } }, res);

        expect(res.status).toHaveBeenCalledWith(401);
        expect(spawn).not.toHaveBeenCalled();
    });

    test('returns 405 for non-POST', async () => {
        const res = mockRes();

        await handler({ method: 'GET', headers: {}, socket: {}, body: { md: '# report' } }, res);

        expect(res.status).toHaveBeenCalledWith(405);
        expect(spawn).not.toHaveBeenCalled();
    });

    test('returns 400 when md is missing', async () => {
        const res = mockRes();

        await handler({ method: 'POST', headers: {}, socket: {}, body: {} }, res);

        expect(res.status).toHaveBeenCalledWith(400);
        expect(spawn).not.toHaveBeenCalled();
    });

    test('passes action / md / runId / sources through to board_query.py', async () => {
        const source = { source_system: 'MANUAL', source_mode: 'manual' };
        const { child, res } = await runSpawned(
            {
                method: 'POST', headers: {}, socket: {},
                body: { md: '# report', workflowRunId: 'RUN-1', sources: [source] },
            },
            JSON.stringify({
                ok: true, docx_path: DOCX_PATH,
                content_sha256: GATE_SHA, approved_version: 1, artifact_sha256: 'b'.repeat(64),
            }),
        );

        expect(child.stdin.write).toHaveBeenCalledWith(expect.stringContaining('"action":"render_docx"'));
        // `md` 仍會送過去，但 code review H-01 之後它只是**一致性宣告**：
        // board_query.py 用它跟核可版本比對 SHA，不會拿它當輸出內容。
        expect(child.stdin.write).toHaveBeenCalledWith(expect.stringContaining('"md":"# report"'));
        expect(child.stdin.write).toHaveBeenCalledWith(expect.stringContaining('"workflowRunId":"RUN-1"'));
        expect(child.stdin.write).toHaveBeenCalledWith(expect.stringContaining('"source_system":"MANUAL"'));
        expect(res.status).toHaveBeenCalledWith(200);
        const body = res.json.mock.calls[0][0];
        expect(body.ok).toBe(true);
        expect(body.docxPath).toBe(DOCX_PATH);
        expect(body.contentSha256).toBe(GATE_SHA);
        // H-05：交付憑證取代了直接回傳路徑給前端當下載參數。
        expect(typeof body.downloadToken).toBe('string');
        expect(body.downloadToken.length).toBeGreaterThan(0);
    });

    test('render 回報的內容雜湊與發布閘不符時回 409，不交付檔案', async () => {
        const { res } = await runSpawned(
            {
                method: 'POST', headers: {}, socket: {},
                body: { md: '# report', workflowRunId: 'RUN-1' },
            },
            JSON.stringify({
                ok: true, docx_path: DOCX_PATH,
                content_sha256: 'c'.repeat(64), approved_version: 1,
            }),
        );

        expect(res.status).toHaveBeenCalledWith(409);
        const body = res.json.mock.calls[0][0];
        expect(body.reasonCode).toBe('CONTENT_MISMATCH');
        expect(body.downloadToken).toBeUndefined();
    });

    test('內容不符（CONTENT_MISMATCH）是業務拒絕，回 409 而非 500', async () => {
        const { res } = await runSpawned(
            {
                method: 'POST', headers: {}, socket: {},
                body: { md: '# 被改過的內容', workflowRunId: 'RUN-1' },
            },
            JSON.stringify({ ok: false, reason_code: 'CONTENT_MISMATCH', error: '內容與核可版本不一致' }),
        );

        expect(res.status).toHaveBeenCalledWith(409);
        expect(res.json.mock.calls[0][0].reasonCode).toBe('CONTENT_MISMATCH');
    });

    test('returns 500 when spawned process reports failure', async () => {
        const { res } = await runSpawned(
            {
                method: 'POST', headers: {}, socket: {},
                body: { md: '# report', workflowRunId: 'RUN-1' },
            },
            JSON.stringify({ ok: false, error: 'render failed' }),
        );

        expect(res.status).toHaveBeenCalledWith(500);
        expect(res.json).toHaveBeenCalledWith({
            ok: false, reasonCode: 'RENDER_FAILED', errorCode: 'INTERNAL_ERROR', errorType: 'public',
            error: '系統暫時無法完成操作，請稍後再試或聯絡系統管理員。',
        });
    });

    test('returns 500 when spawned process emits unparsable stdout', async () => {
        const { res } = await runSpawned(
            {
                method: 'POST', headers: {}, socket: {},
                body: { md: '# report', workflowRunId: 'RUN-1' },
            },
            'not json at all',
        );

        expect(res.status).toHaveBeenCalledWith(500);
        expect(res.json.mock.calls[0][0].errorCode).toBe('INTERNAL_ERROR');
        expect(res.json.mock.calls[0][0].error).not.toContain('Invalid JSON');
    });
});
