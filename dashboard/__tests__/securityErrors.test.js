import { EventEmitter } from 'events';
import { spawn } from 'child_process';
import pipeline from '../pages/api/run-pipeline';
import boardEvents from '../pages/api/board/events';
import a3aImport from '../pages/api/emic-a3a-import';
import draftDocx from '../pages/api/report-draft-docx';
import { runBoardQuery } from '../lib/boardQueryRunner';
import { createHitlSession } from '../lib/hitlSessionStore';
import { spawnPythonScript } from '../lib/pythonRunner';
import { publicResponse, withApiErrors } from '../lib/apiErrors';
import { publicError, UserFacingError } from '../lib/publicErrors';
import { serverErrorMessage } from '../lib/userMessages';

jest.mock('child_process', () => ({ spawn: jest.fn() }));
jest.mock('../lib/auth', () => ({ getUserFromRequest: () => ({ id: 'u1', role: 'editor' }), canCreateHitlSession: () => true }));
jest.mock('../lib/hitlSessionStore', () => ({ createHitlSession: jest.fn(), attachWorkflowRuntime: jest.fn() }));
jest.mock('../lib/pythonRunner', () => ({ spawnPythonScript: jest.fn() }));
jest.mock('../lib/boardQueryRunner', () => ({ runBoardQuery: jest.fn() }));
jest.mock('../lib/logger', () => ({ createLogger: () => ({ error: jest.fn(), warn: jest.fn(), info: jest.fn() }) }));

const PRIVATE = 'PermissionError: /srv/private/report.sqlite SELECT secret FROM private_table';
const oldPython = process.env.PYTHON;
function response() {
    const res = { statusCode: 200, lines: [], writableEnded: false, headersSent: false };
    res.status = jest.fn(code => { res.statusCode = code; return res; });
    res.json = jest.fn(body => { res.body = body; return res; });
    res.setHeader = jest.fn();
    res.flushHeaders = () => { res.headersSent = true; };
    res.write = text => { res.lines.push(JSON.parse(text)); };
    res.end = jest.fn(() => { res.writableEnded = true; });
    return res;
}
function childProcess() {
    const child = new EventEmitter();
    child.stdout = new EventEmitter(); child.stderr = new EventEmitter(); child.stdin = new EventEmitter();
    child.stdout.setEncoding = jest.fn(); child.stderr.setEncoding = jest.fn();
    child.stdin.write = jest.fn(); child.stdin.end = jest.fn(); child.kill = jest.fn();
    return child;
}
beforeEach(() => {
    jest.clearAllMocks(); process.env.PYTHON = 'python';
    createHitlSession.mockImplementation(args => ({ ...args, id: 'SESSION-1', runId: args.runId || 'RUN-1' }));
    spawnPythonScript.mockReturnValue({ status: 0, stdout: JSON.stringify({ threadId: 'THREAD-1' }) });
});
afterAll(() => { if (oldPython === undefined) delete process.env.PYTHON; else process.env.PYTHON = oldPython; });

test.each([false, true])('pipeline error tail is private; failure session survives disconnection=%s', async disconnected => {
    const child = childProcess(); spawn.mockReturnValue(child);
    const req = new EventEmitter(); Object.assign(req, { method: 'POST', body: { data: {} } });
    const res = response(); await pipeline(req, res);
    res.writableEnded = disconnected;
    child.stderr.emit('data', PRIVATE);
    // Unterminated last line must go through the same safe forwarding path.
    child.stdout.emit('data', JSON.stringify({ event: 'error', error: PRIVATE, details: PRIVATE }));
    child.emit('close', 1);
    expect(createHitlSession).toHaveBeenCalledTimes(1);
    const saved = createHitlSession.mock.calls[0][0];
    expect(saved.reviewType).toBe('failed_run'); expect(saved.draftReport).toBeNull();
    expect(saved.failureReason).toContain('[PIPELINE_FAILED]');
    expect(spawnPythonScript.mock.calls[0][1]).toMatchObject({ sessionId: 'SESSION-1', triggerType: 'failed_run' });
    expect(JSON.stringify(saved)).not.toContain('/srv/private');
    expect(JSON.stringify(res.lines)).not.toContain('private_table');
    if (!disconnected) expect(res.lines).toContainEqual(expect.objectContaining({ event: 'review_session', sessionId: 'SESSION-1' }));
});

test.each(['sync', 'async'])('spawn %s failure still creates a session', async mode => {
    const child = childProcess();
    if (mode === 'sync') spawn.mockImplementation(() => { throw new Error(PRIVATE); });
    else spawn.mockReturnValue(child);
    const req = new EventEmitter(); Object.assign(req, { method: 'POST', body: { data: {} } });
    const res = response(); await pipeline(req, res);
    if (mode === 'async') { child.emit('error', new Error(PRIVATE)); child.emit('close', -1); }
    expect(createHitlSession).toHaveBeenCalledTimes(1);
    expect(res.lines.some(e => e.event === 'review_session')).toBe(true);
    expect(JSON.stringify(res.lines)).not.toContain('/srv/private');
});

test('valid progress and successful result are preserved', async () => {
    const child = childProcess(); spawn.mockReturnValue(child);
    const req = new EventEmitter(); Object.assign(req, { method: 'POST', body: { data: {} } });
    const res = response(); await pipeline(req, res);
    const progress = { event: 'stage', stage: 'A4', status: 'running' };
    const result = { event: 'result', result: { runId: 'R1', draftReport: { body: '草稿' } } };
    child.stdout.emit('data', JSON.stringify(progress) + '\n' + JSON.stringify(result)); child.emit('close', 0);
    expect(res.lines).toEqual([progress, result]); expect(createHitlSession).not.toHaveBeenCalled();
});

test.each([boardEvents, pipeline])('invalid PYTHON returns fixed 500 before streaming or spawning', async handler => {
    process.env.PYTHON = 'python -c private';
    const req = new EventEmitter(); Object.assign(req, { method: handler === pipeline ? 'POST' : 'GET', body: { data: {} } });
    const res = response(); await handler(req, res);
    expect(res.statusCode).toBe(500); expect(res.headersSent).toBe(false);
    expect(res.body.errorCode).toBe('PYTHON_CONFIGURATION_ERROR'); expect(spawn).not.toHaveBeenCalled();
    expect(JSON.stringify(res.body)).not.toContain('private');
});

test.each([a3aImport, draftDocx])('backend OS error cannot reach HTTP or the UI', async handler => {
    runBoardQuery.mockResolvedValue({ error: new Error(PRIVATE), status: null, stdout: '', stderr: PRIVATE });
    const body = handler === a3aImport ? { operation: 'list', targetEvent: '示例事件' } : { md: '草稿' };
    const res = response(); await handler({ method: 'POST', body }, res);
    expect(res.statusCode).toBe(500); expect(res.body.errorCode).toBe('INTERNAL_ERROR');
    expect(JSON.stringify(res.body)).not.toContain('/srv/private');
    expect(serverErrorMessage(res.body, 'fallback')).toBe(publicError().error);
});

test('explicit Python business validation remains actionable', async () => {
    runBoardQuery.mockResolvedValue({ status: 0, stdout: JSON.stringify({ ok: false, errorType: 'business', errorCode: 'VALIDATION_ERROR', error: '請填寫來源事件' }) });
    const res = response(); await a3aImport({ method: 'POST', body: { operation: 'list', targetEvent: '示例事件' } }, res);
    expect(res.statusCode).toBe(400); expect(serverErrorMessage(res.body, 'fallback')).toBe('請填寫來源事件');
});

test('unclassified and forged internal message text is never displayed', () => {
    expect(serverErrorMessage({ error: PRIVATE }, 'fallback')).toBe('fallback');
    expect(serverErrorMessage({ ...publicError(), error: PRIVATE }, 'fallback')).toBe(publicError().error);
    expect(JSON.stringify(publicResponse({ error: PRIVATE, stderr: PRIVATE, nested: { failureReason: PRIVATE, lastRuntimeError: PRIVATE } }))).not.toContain('/srv/private');
});

test('runtime error fields keep a known code with its fixed description, never the stored text', () => {
    const fixed = (code) => `[${code}] ${publicError(code).error}`;
    expect(publicResponse({ lastRuntimeError: `[INTERNAL_ERROR] ${PRIVATE}` }).lastRuntimeError).toBe(fixed('INTERNAL_ERROR'));
    expect(publicResponse({ last_error: `[PIPELINE_FAILED] ${PRIVATE}` }).last_error).toBe(fixed('PIPELINE_FAILED'));
    expect(publicResponse({ nested: { lastRuntimeError: PRIVATE } }).nested.lastRuntimeError).toBe(fixed('INTERNAL_ERROR'));
});

test('only explicitly typed application validation exceptions are public', () => {
    for (const [error, status, expected] of [[new UserFacingError('請補齊欄位'), 400, '請補齊欄位'], [new Error(PRIVATE), 500, publicError().error]]) {
        const res = response(); withApiErrors(() => { throw error; })({}, res);
        expect(res.statusCode).toBe(status); expect(res.body.error).toBe(expected);
    }
});
