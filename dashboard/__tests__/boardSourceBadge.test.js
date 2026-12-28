// 看板來源 badge 純函式測試（lib/boardSourceBadge）。
// 對應 1150711 拍板：開設閘門不擋合併 → 首頁要有灰標（未合併原因）與 ⚠ 時效提醒。
import { boardSourceBadge, boardWarningBadge } from '../lib/boardSourceBadge';

describe('boardSourceBadge', () => {
    test('無來源（尚未查詢）回 null', () => {
        expect(boardSourceBadge(null)).toBeNull();
        expect(boardSourceBadge({})).toBeNull();
    });

    test('db → 綠標即時看板資料庫', () => {
        const badge = boardSourceBadge({ sourceUsed: 'db', fallbackReason: null });
        expect(badge.variant).toBe('live');
        expect(badge.label).toContain('即時看板資料庫');
    });

    test('tsv → 黃標離線備份快照＋原因', () => {
        const badge = boardSourceBadge({ sourceUsed: 'tsv', fallbackReason: 'OperationalError: timeout' });
        expect(badge.variant).toBe('fallback');
        expect(badge.label).toContain('離線備份快照');
        expect(badge.title).toContain('OperationalError: timeout');
    });

    test('none → 灰標未合併，已知原因翻成白話', () => {
        const badge = boardSourceBadge({ sourceUsed: 'none', fallbackReason: 'disabled' });
        expect(badge.variant).toBe('skipped');
        expect(badge.label).toContain('看板未合併');
        expect(badge.title).toContain('EOC_PIPELINE_BOARD_ENRICH=off');
    });

    test('none → 未知原因原字串直出、缺原因給「原因不明」', () => {
        expect(boardSourceBadge({ sourceUsed: 'none', fallbackReason: 'KeyError: rescue' }).title)
            .toContain('KeyError: rescue');
        expect(boardSourceBadge({ sourceUsed: 'none' }).title).toContain('原因不明');
    });
});

describe('boardWarningBadge', () => {
    test('無 warning 回 null（含 boardSource 缺席）', () => {
        expect(boardWarningBadge(null)).toBeNull();
        expect(boardWarningBadge({ sourceUsed: 'db' })).toBeNull();
    });

    test('有 warning → ⚠ 時效提醒，tooltip 帶全文', () => {
        const warning = '應變中心開設狀態未確認（看板最新報次：2026-07-10T22:28:32+08:00）；已照常合併看板資料，請確認資料時效';
        const badge = boardWarningBadge({ sourceUsed: 'db', warning });
        expect(badge.variant).toBe('warn');
        expect(badge.label).toContain('看板資料時效提醒');
        expect(badge.title).toBe(warning);
    });

    // 出動人車空資料警告（2026-07-20 方案B）：label 換白話缺料提示
    test('人車出動空資料 warning → label 顯示缺人車出動資料', () => {
        const warning = '看板尚無人車出動資料（EMIC 亦無臺東資料），柒章將全 0；若實際有出動請至看板「人車出動」補填';
        const badge = boardWarningBadge({ sourceUsed: 'db', warning });
        expect(badge.variant).toBe('warn');
        expect(badge.label).toContain('缺人車出動資料');
        expect(badge.title).toBe(warning);
    });

    test('時效＋人車出動警告並存 → 以缺料為主 label、tooltip 帶全文', () => {
        const warning = '應變中心開設狀態未確認（看板無可解析的報次時間）；已照常合併看板資料，請確認資料時效；看板尚無人車出動資料，柒章合計已改用 EMIC A3 縣級總量（僅合計列，鄉鎮明細為 0）；若實際有出動請至看板「人車出動」補填';
        const badge = boardWarningBadge({ sourceUsed: 'db', warning });
        expect(badge.label).toContain('缺人車出動資料');
        expect(badge.title).toContain('EMIC A3');
        expect(badge.title).toContain('請確認資料時效');
    });
});
