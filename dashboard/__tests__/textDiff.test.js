// lib/textDiff 單元測試 — 確認「修改前後」逐行對比正確標出新增/刪除。
import { diffReportLines, toReportText } from '../lib/textDiff';

describe('toReportText', () => {
    test('字串原樣回傳', () => {
        expect(toReportText('hello')).toBe('hello');
    });
    test('物件取 body 欄位', () => {
        expect(toReportText({ body: '報告內文', title: 'x' })).toBe('報告內文');
    });
    test('null / undefined → 空字串', () => {
        expect(toReportText(null)).toBe('');
        expect(toReportText(undefined)).toBe('');
    });
});

describe('diffReportLines', () => {
    test('完全相同 → 全部 equal、無增刪', () => {
        const { segments, summary } = diffReportLines('一\n二\n三', '一\n二\n三');
        expect(summary).toEqual({ added: 0, removed: 0, unchanged: 3 });
        expect(segments.every((s) => s.type === 'equal')).toBe(true);
    });

    test('中間改一行 → 標出 1 刪除 + 1 新增', () => {
        const before = '壹、災情簡要\n貳、處置作為\n參、統計';
        const after = '壹、災情簡要\n貳、處置作為（已更新）\n參、統計';
        const { summary } = diffReportLines(before, after);
        expect(summary.added).toBe(1);
        expect(summary.removed).toBe(1);
        expect(summary.unchanged).toBe(2);
    });

    test('純新增段落 → 只有 added', () => {
        const { summary } = diffReportLines('一\n二', '一\n二\n三');
        expect(summary).toEqual({ added: 1, removed: 0, unchanged: 2 });
    });

    test('純刪除段落 → 只有 removed', () => {
        const { summary } = diffReportLines('一\n二\n三', '一\n三');
        expect(summary).toEqual({ added: 0, removed: 1, unchanged: 2 });
    });

    test('支援物件型報告（{ body }）', () => {
        const { summary } = diffReportLines({ body: 'a\nb' }, { body: 'a\nb\nc' });
        expect(summary.added).toBe(1);
        expect(summary.unchanged).toBe(2);
    });

    test('segments 順序可重建改後文字（added + equal 串接）', () => {
        const { segments } = diffReportLines('一\n二', '一\nX\n二');
        const rebuilt = segments
            .filter((s) => s.type !== 'removed')
            .map((s) => s.text)
            .join('\n');
        expect(rebuilt).toBe('一\nX\n二');
    });
});
