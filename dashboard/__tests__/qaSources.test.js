/**
 * features/qa/sources — formatSourceChip 容錯測試（QA chip 強化）。
 * 確認 sources/snippet 各種缺欄情境都產出合理 label/title，不丟例外。
 */
import { formatSourceChip } from '../features/qa/sources';

describe('formatSourceChip', () => {
    test('完整來源 → label 含頁碼+標題；title 含 snippet 與相關度', () => {
        const { label, title } = formatSourceChip({
            slide: 3, title: '登入作業', snippet: '開啟首頁輸入帳密', score: 0.876,
        });
        expect(label).toBe('📖 第 3 頁「登入作業」');
        expect(title).toContain('第 3 頁 · 登入作業');
        expect(title).toContain('開啟首頁輸入帳密');
        expect(title).toContain('相關度 0.88');
    });

    test('缺 title → label 只剩頁碼，不報錯', () => {
        const { label, title } = formatSourceChip({ slide: 7 });
        expect(label).toBe('📖 第 7 頁');
        expect(title).toBe('第 7 頁');
    });

    test('缺 snippet / score → title 不含相關度，不報錯', () => {
        const { title } = formatSourceChip({ slide: 5, title: '通報單' });
        expect(title).toBe('第 5 頁 · 通報單');
        expect(title).not.toContain('相關度');
    });

    test('完全空物件 / undefined → 安全回退', () => {
        expect(() => formatSourceChip(undefined)).not.toThrow();
        expect(formatSourceChip({}).label).toBe('📖 出處');
    });

    test('長標題不丟例外（撐破由 CSS ellipsis 處理）', () => {
        const long = '一'.repeat(200);
        const { label } = formatSourceChip({ slide: 9, title: long });
        expect(label).toContain(long);
    });
});
