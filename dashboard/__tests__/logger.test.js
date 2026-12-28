/**
 * Dashboard 結構化 logger 測試（DEVLOG-010）。
 */
import { formatLogLine, normalizeContext, createLogger } from '../lib/logger';

const FIXED = new Date('2026-05-25T01:02:03.000Z');

describe('formatLogLine', () => {
    test('輸出對齊後端 JsonFormatter 形狀（timestamp/level/logger/message）', () => {
        const obj = JSON.parse(formatLogLine('ERROR', 'api/kpi', '載入失敗', undefined, FIXED));
        expect(obj).toEqual({
            timestamp: '2026-05-25T01:02:03.000Z',
            level: 'ERROR',
            logger: 'api/kpi',
            message: '載入失敗',
        });
    });

    test('合併額外結構化欄位', () => {
        const obj = JSON.parse(formatLogLine('INFO', 'api/x', 'ok', { runId: 'R-1', count: 3 }, FIXED));
        expect(obj.runId).toBe('R-1');
        expect(obj.count).toBe(3);
    });
});

describe('normalizeContext', () => {
    test('Error → { error, stack }', () => {
        const n = normalizeContext(new Error('boom'));
        expect(n.error).toBe('boom');
        expect(typeof n.stack).toBe('string');
    });

    test('物件內含 Error 值 → 轉成訊息', () => {
        const n = normalizeContext({ syncError: new Error('sync failed'), id: 7 });
        expect(n.syncError).toBe('sync failed');
        expect(n.id).toBe(7);
    });

    test('字串/數字 → { detail }；undefined → undefined', () => {
        expect(normalizeContext('hi')).toEqual({ detail: 'hi' });
        expect(normalizeContext(undefined)).toBeUndefined();
    });
});

describe('createLogger', () => {
    const ORIG = process.env.EOC_LOG_FORMAT;
    afterEach(() => {
        if (ORIG === undefined) delete process.env.EOC_LOG_FORMAT;
        else process.env.EOC_LOG_FORMAT = ORIG;
        jest.restoreAllMocks();
    });

    test('json 模式：error 寫一行 JSON 到 stderr', () => {
        process.env.EOC_LOG_FORMAT = 'json';
        const spy = jest.spyOn(process.stderr, 'write').mockImplementation(() => true);
        createLogger('api/test').error('壞了', new Error('xx'));
        expect(spy).toHaveBeenCalledTimes(1);
        const line = spy.mock.calls[0][0];
        const obj = JSON.parse(line);
        expect(obj.level).toBe('ERROR');
        expect(obj.logger).toBe('api/test');
        expect(obj.error).toBe('xx');
    });

    test('plain 模式（預設）：走 console，不碰 process.stderr.write', () => {
        delete process.env.EOC_LOG_FORMAT;
        const errSpy = jest.spyOn(console, 'error').mockImplementation(() => {});
        createLogger('api/test').error('壞了', new Error('xx'));
        expect(errSpy).toHaveBeenCalledTimes(1);
        expect(errSpy.mock.calls[0][0]).toContain('[api/test] 壞了');
    });
});
