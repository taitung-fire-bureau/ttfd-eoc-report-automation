/**
 * 外部程式審查 2026-09-16 H-02：不可拿來源模式當事件身分。
 *
 * 實測重現過的失敗：兩個不同災害都沒選看板事件，首頁各送 `eventName: "real"`，
 * 於是帳本裡是同一個 event_key，第二報拿第一報當 N-1 基準 →
 * X1 產生 E009、全欄位引擎產生 NV-X001，兩個都是不該存在的異常。
 * `"real"` 是非空字串，後端「認不出事件就不比」的守門攔不到它。
 */
import { resolveReportEventName, resolveReportStateKey } from '../lib/reportEventKey';

describe('resolveReportEventName — 送進產報流程的事件身分', () => {
    it('有選看板事件就用它', () => {
        expect(resolveReportEventName('山陀兒')).toBe('山陀兒');
    });

    it('前後空白會被去掉（避免同一事件被當成兩個）', () => {
        expect(resolveReportEventName('  山陀兒  ')).toBe('山陀兒');
    });

    it.each(['real', 'mock', 'default', 'REAL', 'Mock'])(
        '來源模式 %s 不是事件名，一律回 null', (mode) => {
            expect(resolveReportEventName(mode)).toBeNull();
        });

    it.each([null, undefined, '', '   '])(
        '沒有事件名時回 null 而不是編一個（%p）', (value) => {
            expect(resolveReportEventName(value)).toBeNull();
        });
});

describe('resolveReportStateKey — /api/report-state 的前端快照鍵', () => {
    it('有事件名時用事件名', () => {
        expect(resolveReportStateKey('山陀兒', 'real')).toBe('山陀兒');
    });

    it('沒有事件名時**保留**以來源分桶——它只是瀏覽器端暫存，不進帳本、不參與跨報比對', () => {
        expect(resolveReportStateKey('', 'real')).toBe('real');
        expect(resolveReportStateKey(null, 'mock')).toBe('mock');
    });

    it('兩者都沒有時回 default', () => {
        expect(resolveReportStateKey(null, null)).toBe('default');
    });
});

describe('兩支函式的分野', () => {
    it('沒選事件時，快照鍵有值但事件身分是 null——這正是本次修正的重點', () => {
        expect(resolveReportStateKey(null, 'real')).toBe('real');
        expect(resolveReportEventName(null)).toBeNull();
    });
});
