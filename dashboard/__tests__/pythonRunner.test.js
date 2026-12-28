/**
 * lib/pythonRunner.spawnPythonScriptAsync 行為鎖定（T5，DEVLOG-035）。
 * 在 T7 把 transport 改成 sidecar 之前，先把現有 async spawn 的關鍵行為釘死：
 *   ① timeout → kill 子程序且 resolve timedOut:true
 *   ② stdin EPIPE 被吞，不外拋
 *   ③ close(code) 正常 settle；settled 後再有事件不二次改寫結果
 *
 * 以 jest.mock('child_process') 注入假子程序；設 process.env.PYTHON 跳過 fs 偵測。
 */
import { EventEmitter } from 'events';

import { spawn } from 'child_process';
import { spawnPythonScriptAsync } from '../lib/pythonRunner';

jest.mock('child_process', () => ({ spawn: jest.fn(), spawnSync: jest.fn() }));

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

describe('spawnPythonScriptAsync', () => {
    const OLD_ENV = process.env.PYTHON;

    beforeAll(() => { process.env.PYTHON = 'python'; }); // 跳過 .venv 偵測
    afterAll(() => { process.env.PYTHON = OLD_ENV; });
    beforeEach(() => jest.clearAllMocks());

    test('逾時 → kill 子程序且 resolve timedOut:true', async () => {
        jest.useFakeTimers();
        const child = makeFakeChild();
        spawn.mockReturnValue(child);

        const p = spawnPythonScriptAsync('s.py', { q: 1 }, { timeoutMs: 1000 });
        jest.advanceTimersByTime(1000);
        const result = await p;

        expect(child.kill).toHaveBeenCalled();
        expect(result.timedOut).toBe(true);
        expect(result.status).toBeNull();
        jest.useRealTimers();
    });

    test('stdin EPIPE 被吞，不外拋；隨後 close 正常 settle', async () => {
        const child = makeFakeChild();
        spawn.mockReturnValue(child);

        const p = spawnPythonScriptAsync('s.py', { q: 1 }, { timeoutMs: 9999 });
        expect(() => child.stdin.emit('error', new Error('EPIPE'))).not.toThrow();
        child.stdout.emit('data', '{"ok":true}');
        child.emit('close', 0);

        const result = await p;
        expect(result.status).toBe(0);
        expect(result.stdout).toContain('ok');
        expect(result.timedOut).toBe(false);
    });

    test('close 後 settled，再來事件不改寫結果', async () => {
        const child = makeFakeChild();
        spawn.mockReturnValue(child);

        const p = spawnPythonScriptAsync('s.py', { q: 1 }, { timeoutMs: 9999 });
        child.emit('close', 0);
        child.emit('close', 1);            // 第二次 close 應被 settled 旗標擋掉
        child.emit('error', new Error('late')); // 遲到的 error 同樣不該改寫

        const result = await p;
        expect(result.status).toBe(0);
        expect(result.error).toBeNull();
    });
});
