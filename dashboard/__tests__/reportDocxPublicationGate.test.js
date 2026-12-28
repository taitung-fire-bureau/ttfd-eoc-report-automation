import { EventEmitter } from 'events';

import { spawn } from 'child_process';
import handler from '../pages/api/report-docx';
import { canPublishReport, getUserFromRequest } from '../lib/auth';
import { spawnPythonScript } from '../lib/pythonRunner';
import { logAction } from '../lib/actionLogger';

// 階段 6 驗收查出：/api/report-docx 只要 canCreateHitlSession（含 editor）就能把
// 任意 Markdown 轉成範本 A 正式格式 DOCX，傳進去的 workflowRunId 從未被驗證——
// 也就是「未經人工核可即可產出正式發布版本」的一條完整旁路。
// 這份測試守住修補後的行為：發布是獨立權限 + 必須通過發布閘 + 必留稽核紀錄。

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

const GATE_SHA = 'a'.repeat(64);
const ARTIFACT_SHA = 'b'.repeat(64);
const RENDER_OK = JSON.stringify({
    ok: true, docx_path: 'C:/tmp/r.docx',
    content_sha256: GATE_SHA, approved_version: 1, artifact_sha256: ARTIFACT_SHA,
});

/** 跑 handler，並在 board_query.py 被 spawn 後餵它一行 JSON。 */
async function run(body, renderStdout = RENDER_OK) {
    const child = makeFakeChild();
    spawn.mockReturnValue(child);
    const res = mockRes();
    const promise = handler({ method: 'POST', headers: {}, socket: {}, body }, res);
    // 讓 handler 先跑完發布閘（同步 spawnPythonScript）再回應 render 子程序
    await Promise.resolve();
    await Promise.resolve();
    child.stdout.emit('data', renderStdout);
    child.emit('close', 0);
    await promise;
    return res;
}

/**
 * 發布閘 CLI 的回應。
 *
 * code review M-01 之後 Node 端會逐欄比對 `action` 與 `runId`，所以這裡預設把它們
 * 補成「回答的就是我問的那一題」；要測協定違規的案例請自己覆寫這兩欄。
 */
function gateReturns(payload) {
    spawnPythonScript.mockImplementation((scriptPath, requestPayload) => {
        if (String(scriptPath).includes('publication_check.py')) {
            const body = {
                action: requestPayload?.action,
                runId: requestPayload?.runId,
                ...payload,
            };
            return { status: 0, stdout: JSON.stringify(body), stderr: '', error: null };
        }
        return { status: 0, stdout: '{}', stderr: '', error: null };
    });
}

describe('/api/report-docx 發布閘（階段 6）', () => {
    const OLD_PYTHON = process.env.PYTHON;

    beforeEach(() => {
        jest.clearAllMocks();
        process.env.PYTHON = 'python';
        getUserFromRequest.mockReturnValue({
            id: 'u1', username: 'reviewer1', displayName: '陳同仁', role: 'reviewer',
        });
        canPublishReport.mockReturnValue(true);
        gateReturns({ ok: true, publishable: true, contentSha256: GATE_SHA, approvedVersion: 1 });
    });

    afterAll(() => {
        if (OLD_PYTHON === undefined) delete process.env.PYTHON;
        else process.env.PYTHON = OLD_PYTHON;
    });

    describe('授權', () => {
        test('未登入回 401，不碰發布閘也不 render', async () => {
            getUserFromRequest.mockReturnValue(null);
            const res = mockRes();
            await handler({ method: 'POST', headers: {}, socket: {}, body: { md: '# r' } }, res);
            expect(res.status).toHaveBeenCalledWith(401);
            expect(spawnPythonScript).not.toHaveBeenCalled();
            expect(spawn).not.toHaveBeenCalled();
        });

        test('沒有發布權限（editor）回 403——發布權限不再寬於核可權限', async () => {
            getUserFromRequest.mockReturnValue({ id: 'u2', username: 'ed', role: 'editor' });
            canPublishReport.mockReturnValue(false);
            const res = mockRes();
            await handler({
                method: 'POST', headers: {}, socket: {},
                body: { md: '# r', workflowRunId: 'RUN-1' },
            }, res);
            expect(res.status).toHaveBeenCalledWith(403);
            expect(res.json.mock.calls[0][0].error).toContain('沒有發布權限');
            expect(spawn).not.toHaveBeenCalled();
        });

        test('非 POST 回 405', async () => {
            const res = mockRes();
            await handler({ method: 'GET', headers: {}, socket: {}, body: {} }, res);
            expect(res.status).toHaveBeenCalledWith(405);
        });
    });

    describe('不得繞過人工核可', () => {
        test('未核可的報告回 409，且不產生 DOCX', async () => {
            gateReturns({
                ok: false, publishable: false, reasonCode: 'NOT_APPROVED',
                errorType: 'business', errorCode: 'VALIDATION_ERROR', error: '本報尚未經人工核可，目前只是 AI 草稿，不能輸出為正式發布版本。',
            });
            const res = mockRes();
            await handler({
                method: 'POST', headers: {}, socket: {},
                body: { md: '# r', workflowRunId: 'RUN-1' },
            }, res);

            expect(res.status).toHaveBeenCalledWith(409);
            expect(res.json.mock.calls[0][0].reasonCode).toBe('NOT_APPROVED');
            expect(spawn).not.toHaveBeenCalled();
            expect(logAction).not.toHaveBeenCalled();
        });

        test('數值檢核未通過的報告回 409，理由指向數值而非核可', async () => {
            gateReturns({
                ok: false, publishable: false, reasonCode: 'VALIDATION_NOT_PASSED',
                errorType: 'business', errorCode: 'VALIDATION_ERROR', error: '本報的自動數值檢核尚未通過，禁止發布。',
            });
            const res = mockRes();
            await handler({
                method: 'POST', headers: {}, socket: {},
                body: { md: '# r', workflowRunId: 'RUN-1' },
            }, res);
            expect(res.json.mock.calls[0][0].reasonCode).toBe('VALIDATION_NOT_PASSED');
            expect(spawn).not.toHaveBeenCalled();
        });

        test('缺 workflowRunId 回 400——無從回溯帳本就不得輸出正式格式', async () => {
            const res = mockRes();
            await handler({
                method: 'POST', headers: {}, socket: {}, body: { md: '# r' },
            }, res);

            expect(res.status).toHaveBeenCalledWith(400);
            expect(res.json.mock.calls[0][0].reasonCode).toBe('MISSING_RUN_ID');
            expect(spawnPythonScript).not.toHaveBeenCalled();
            expect(spawn).not.toHaveBeenCalled();
        });

        test('空白 md 仍先擋在 400', async () => {
            const res = mockRes();
            await handler({
                method: 'POST', headers: {}, socket: {},
                body: { md: '   ', workflowRunId: 'RUN-1' },
            }, res);
            expect(res.status).toHaveBeenCalledWith(400);
            expect(spawn).not.toHaveBeenCalled();
        });
    });

    describe('放行路徑', () => {
        test('已核可的報告產出 DOCX 並回 200', async () => {
            const res = await run({ md: '# report', workflowRunId: 'RUN-1', sources: [] });
            expect(res.status).toHaveBeenCalledWith(200);
            const body = res.json.mock.calls[0][0];
            expect(body).toMatchObject({
                ok: true, docxPath: 'C:/tmp/r.docx',
                contentSha256: GATE_SHA, approvedVersion: 1,
            });
            // H-05：檔案交付要憑證，不再回傳裸路徑給前端當下載參數。
            expect(typeof body.downloadToken).toBe('string');
        });

        test('發布閘先 check 再 publish，publish 帶操作者與角色', async () => {
            await run({ md: '# report', workflowRunId: 'RUN-1' });

            const gateCalls = spawnPythonScript.mock.calls
                .filter(([p]) => String(p).includes('publication_check.py'))
                .map(([, payload]) => payload);
            expect(gateCalls).toHaveLength(2);
            expect(gateCalls[0].action).toBe('check');
            expect(gateCalls[1]).toMatchObject({
                action: 'publish', runId: 'RUN-1', actor: 'reviewer1', actorRole: 'reviewer',
                artifact: 'docx',
                // H-01：稽核事件要記「發出去的那份檔案」的指紋與路徑。
                artifactPath: 'C:/tmp/r.docx',
                artifactSha256: ARTIFACT_SHA,
            });
        });

        test('留下 PUBLISH 稽核紀錄（操作者、角色、run_id）', async () => {
            await run({ md: '# report', workflowRunId: 'RUN-1' });

            expect(logAction).toHaveBeenCalledTimes(1);
            const entry = logAction.mock.calls[0][0];
            expect(entry.action).toBe('PUBLISH');
            expect(entry.user.role).toBe('reviewer');
            expect(entry.details.runId).toBe('RUN-1');
            expect(entry.details.docxPath).toBe('C:/tmp/r.docx');
            expect(entry.details.contentSha256).toBe(GATE_SHA);
            expect(entry.details.artifactSha256).toBe(ARTIFACT_SHA);
        });
    });

    describe('失敗路徑', () => {
        test('render 失敗時不記發布事件', async () => {
            const res = await run(
                { md: '# report', workflowRunId: 'RUN-1' },
                JSON.stringify({ ok: false, error: 'render failed' }),
            );
            expect(res.status).toHaveBeenCalledWith(500);
            expect(logAction).not.toHaveBeenCalled();
            const publishCalls = spawnPythonScript.mock.calls
                .filter(([, payload]) => payload?.action === 'publish');
            expect(publishCalls).toHaveLength(0);
        });

        test('稽核事件寫不進去時回 500，不回報成功', async () => {
            spawnPythonScript.mockImplementation((scriptPath, payload) => {
                if (!String(scriptPath).includes('publication_check.py')) {
                    return { status: 0, stdout: '{}', stderr: '', error: null };
                }
                if (payload.action === 'publish') {
                    return {
                        status: 0,
                        stdout: JSON.stringify({
                            ok: false, action: 'publish', runId: payload.runId,
                            reasonCode: 'AUDIT_WRITE_FAILED',
                            message: '發布稽核紀錄寫入失敗，已中止發布。',
                        }),
                        stderr: '', error: null,
                    };
                }
                return {
                    status: 0,
                    stdout: JSON.stringify({
                        ok: true, action: payload.action, runId: payload.runId,
                        publishable: true, contentSha256: GATE_SHA, approvedVersion: 1,
                    }),
                    stderr: '', error: null,
                };
            });

            const res = await run({ md: '# report', workflowRunId: 'RUN-1' });
            expect(res.status).toHaveBeenCalledWith(500);
            expect(res.json.mock.calls[0][0].reasonCode).toBe('AUDIT_WRITE_FAILED');
            expect(logAction).not.toHaveBeenCalled();
        });

        test.each([
            ['ok 是字串 "false"', { ok: 'false', publishable: true }],
            ['ok 是數字 1', { ok: 1, publishable: true }],
            ['ok:true 但 publishable:false', { ok: true, publishable: false }],
            ['ok:true 但缺 contentSha256', { ok: true, publishable: true }],
        ])(
            'code review M-01：合法 JSON 但型別/欄位不符（%s）一律回 500，不放行 render',
            async (_label, payload) => {
                gateReturns(payload);
                const res = mockRes();
                await handler({
                    method: 'POST', headers: {}, socket: {},
                    body: { md: '# r', workflowRunId: 'RUN-1' },
                }, res);

                expect(res.status).toHaveBeenCalledWith(500);
                expect(res.json.mock.calls[0][0].reasonCode).toBe('PROTOCOL_ERROR');
                expect(spawn).not.toHaveBeenCalled();
                expect(logAction).not.toHaveBeenCalled();
            },
        );

        test('code review M-01：發布閘回的 runId 不是我問的那一個，回 500 不放行', async () => {
            spawnPythonScript.mockImplementation((scriptPath, payload) => {
                if (String(scriptPath).includes('publication_check.py')) {
                    return {
                        status: 0,
                        stdout: JSON.stringify({
                            ok: true, action: payload.action, runId: 'OTHER-RUN',
                            publishable: true, contentSha256: GATE_SHA,
                        }),
                        stderr: '', error: null,
                    };
                }
                return { status: 0, stdout: '{}', stderr: '', error: null };
            });

            const res = mockRes();
            await handler({
                method: 'POST', headers: {}, socket: {},
                body: { md: '# r', workflowRunId: 'RUN-1' },
            }, res);

            expect(res.status).toHaveBeenCalledWith(500);
            expect(res.json.mock.calls[0][0].reasonCode).toBe('PROTOCOL_ERROR');
            expect(spawn).not.toHaveBeenCalled();
        });

        test('code review H-01：內容與核可版本不符時回 409，不記發布事件也不發憑證', async () => {
            const res = await run(
                { md: '# 被改過的內容', workflowRunId: 'RUN-1' },
                JSON.stringify({
                    ok: false, reason_code: 'CONTENT_MISMATCH',
                    error: '畫面上的報告內容與人工核可的版本不一致，不予輸出正式格式文件。',
                }),
            );

            expect(res.status).toHaveBeenCalledWith(409);
            expect(res.json.mock.calls[0][0].reasonCode).toBe('CONTENT_MISMATCH');
            expect(res.json.mock.calls[0][0].downloadToken).toBeUndefined();
            expect(logAction).not.toHaveBeenCalled();
            const publishCalls = spawnPythonScript.mock.calls
                .filter(([, payload]) => payload?.action === 'publish');
            expect(publishCalls).toHaveLength(0);
        });

        test('稽核寫入失敗時不簽發交付憑證——檔案已落地也交付不出去', async () => {
            spawnPythonScript.mockImplementation((scriptPath, payload) => {
                if (!String(scriptPath).includes('publication_check.py')) {
                    return { status: 0, stdout: '{}', stderr: '', error: null };
                }
                if (payload.action === 'publish') {
                    return {
                        status: 0,
                        stdout: JSON.stringify({
                            ok: false, action: 'publish', runId: payload.runId,
                            reasonCode: 'AUDIT_WRITE_FAILED', message: '寫入失敗',
                        }),
                        stderr: '', error: null,
                    };
                }
                return {
                    status: 0,
                    stdout: JSON.stringify({
                        ok: true, action: payload.action, runId: payload.runId,
                        publishable: true, contentSha256: GATE_SHA, approvedVersion: 1,
                    }),
                    stderr: '', error: null,
                };
            });

            const res = await run({ md: '# report', workflowRunId: 'RUN-1' });
            expect(res.json.mock.calls[0][0].downloadToken).toBeUndefined();
        });

        test('發布閘程序本身壞掉時回 500，不 fail-open 放行', async () => {
            spawnPythonScript.mockImplementation((scriptPath) => {
                if (String(scriptPath).includes('publication_check.py')) {
                    return { status: 1, stdout: '', stderr: 'boom', error: null };
                }
                return { status: 0, stdout: '{}', stderr: '', error: null };
            });

            const res = mockRes();
            await handler({
                method: 'POST', headers: {}, socket: {},
                body: { md: '# r', workflowRunId: 'RUN-1' },
            }, res);

            expect(res.status).toHaveBeenCalledWith(500);
            expect(spawn).not.toHaveBeenCalled();
        });
    });
});
