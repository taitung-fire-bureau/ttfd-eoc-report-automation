// 氣象來源 badge 純函式測試（lib/cwaSourceBadge，DEVLOG-059）。
// 對應成果簡報 P9：「畫面用綠／黃標籤標明這是即時的還是備份的」＋差距表 C18。
import { cwaPartialBadge, cwaSourceBadge } from '../lib/cwaSourceBadge';

const live = { status: 'ok', freshness: 'live', sourceMode: 'primary', obsTime: null };

function item(overrides) {
    return {
        status: 'fallback',
        freshness: 'fallback',
        sourceMode: 'fallback',
        obsTime: '2026-08-28T08:20:00+08:00',
        ageMinutes: 40,
        maxAgeMinutes: 180,
        warning: null,
        ...overrides,
    };
}

describe('cwaSourceBadge', () => {
    test('尚未查詢回 null', () => {
        expect(cwaSourceBadge(null)).toBeNull();
        expect(cwaSourceBadge({})).toBeNull();
    });

    test('兩項皆即時 → 綠標', () => {
        const badge = cwaSourceBadge({ status: 'ok', rainfall: live, wind: live });
        expect(badge.variant).toBe('live');
        expect(badge.label).toContain('中央氣象署即時');
    });

    test('備援命中 → 黃標並標明資料時間', () => {
        const badge = cwaSourceBadge({ rainfall: item(), wind: item() });
        expect(badge.variant).toBe('fallback');
        expect(badge.label).toContain('氣象備援');
        expect(badge.label).toContain('2026-08-28 08:20');
        expect(badge.title).toContain('已 40 分鐘');
    });

    test('過期備援 → 紅標，且說明不得視為即時', () => {
        const badge = cwaSourceBadge({
            rainfall: item({ status: 'stale', freshness: 'stale', ageMinutes: 260 }),
            wind: live,
        });
        expect(badge.variant).toBe('stale');
        expect(badge.label).toContain('過期');
        expect(badge.title).toContain('不得視為即時資料');
        expect(badge.title).toContain('180');
    });

    test('完全無資料 → 紅標，說明維持空白不填推估值', () => {
        const badge = cwaSourceBadge({
            rainfall: item({ status: 'unavailable', freshness: 'unavailable', obsTime: null }),
            wind: item({ status: 'unavailable', freshness: 'unavailable', obsTime: null }),
        });
        expect(badge.variant).toBe('stale');
        expect(badge.label).toContain('無法取得');
        expect(badge.title).toContain('不填入推估值');
    });

    test('取兩項中較嚴重的一態，不得被還活著的那一項洗綠', () => {
        const badge = cwaSourceBadge({ rainfall: live, wind: item({ status: 'stale' }) });
        expect(badge.variant).toBe('stale');
    });

    test('後端已給 warning 時直接沿用，不自行改寫文案', () => {
        const badge = cwaSourceBadge({ rainfall: item({ warning: '自訂警語' }), wind: live });
        expect(badge.title).toBe('自訂警語');
    });

    test('小時級年齡改用小時顯示', () => {
        const badge = cwaSourceBadge({ rainfall: item({ ageMinutes: 150 }), wind: item({ ageMinutes: 150 }) });
        expect(badge.title).toContain('2.5 小時');
    });
});

describe('cwaPartialBadge', () => {
    test('兩項同態時不提醒', () => {
        expect(cwaPartialBadge({ rainfall: live, wind: live })).toBeNull();
        expect(cwaPartialBadge({ rainfall: item(), wind: item() })).toBeNull();
    });

    test('只有風速降級時明講是風速', () => {
        const badge = cwaPartialBadge({ rainfall: live, wind: item() });
        expect(badge.label).toContain('僅風速降級');
        expect(badge.title).toContain('雨量為即時資料');
    });

    test('只有雨量降級時明講是雨量', () => {
        const badge = cwaPartialBadge({ rainfall: item(), wind: live });
        expect(badge.label).toContain('僅雨量降級');
    });

    test('資料不全時不提醒', () => {
        expect(cwaPartialBadge(null)).toBeNull();
        expect(cwaPartialBadge({ rainfall: live })).toBeNull();
    });
});
