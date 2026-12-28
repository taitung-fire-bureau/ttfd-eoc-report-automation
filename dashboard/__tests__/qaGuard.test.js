/**
 * lib/qaGuard — 併發 + rate limit 護欄單測（T3，DEVLOG-035）。
 * 鎖住三條：併發上限回 busy、release 後可再取、同使用者超量回 rate_limited。
 */
import { acquire, release, _reset, _limits } from '../lib/qaGuard';

describe('qaGuard — 併發 + rate limit', () => {
    beforeEach(() => _reset());

    test('併發額滿 → busy（用不同使用者避免撞 rate）', () => {
        for (let i = 0; i < _limits.MAX_CONCURRENCY; i += 1) {
            expect(acquire(`u${i}`).ok).toBe(true);
        }
        expect(acquire('uX')).toEqual({ ok: false, reason: 'busy' });
    });

    test('release 後釋出名額 → 可再取得', () => {
        for (let i = 0; i < _limits.MAX_CONCURRENCY; i += 1) acquire(`u${i}`);
        release();
        expect(acquire('uY').ok).toBe(true);
    });

    test('同一使用者每分鐘超量 → rate_limited（每次取後即釋放，純測 rate）', () => {
        for (let i = 0; i < _limits.RATE_PER_MIN; i += 1) {
            expect(acquire('same').ok).toBe(true);
            release();
        }
        expect(acquire('same')).toEqual({ ok: false, reason: 'rate_limited' });
    });
});
