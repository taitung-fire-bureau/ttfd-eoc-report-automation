// 報告 Markdown 共用工具測試（lib/reportMarkdown，DEVLOG-045）。
import { cleanReportText, renderReportHtml } from '../lib/reportMarkdown';

test('revision preview preserves extra blank lines and trailing blank lines without changing normal export', () => {
    const source = '第一段\n\n\n第二段\n\n';
    const html = renderReportHtml(source, {preserveBlankLines:true});
    expect((html.match(/class="preview-blank-line"/g) || []).length).toBe(3);
    expect(html).toContain('<p>第一段</p>');
    expect(renderReportHtml(source)).not.toContain('preview-blank-line');
    expect(renderReportHtml('|欄位|\n|---|\n|資料|\n\n', {preserveBlankLines:true})).toContain('<table>');
});

describe('cleanReportText', () => {
    test('清除 EVD 代碼與「參考來源」尾段', () => {
        const md = '# 標題\n內文 [EVD-20260711-CWA-001] 資料\n\n## 參考來源\n- EVD-1\n- EVD-2';
        const out = cleanReportText(md);
        expect(out).not.toContain('EVD-');
        expect(out).not.toContain('參考來源');
        expect(out).toContain('內文 資料');
    });

    test('空輸入回空字串', () => {
        expect(cleanReportText('')).toBe('');
        expect(cleanReportText(null)).toBe('');
    });
});

describe('renderReportHtml', () => {
    test('目前版型依指定八單位只列人車並將海巡顯示在其他群組', () => {
        const headers = ['鄉鎮市', '受困(人)', '搶救(人)', '送水(次)',
            ...['消防', '義消', '民間', '警察', '義警', '民防', '國軍', '海巡'].flatMap(x => [`${x}(人)`, `${x}(車)`])];
        const html = renderReportHtml(`| ${headers.join(' | ')} |\n| ${headers.map(() => '---').join(' | ')} |\n| 臺東市 | ${headers.slice(1).map((_, i) => i).join(' | ')} |`);
        expect(html).toContain('colspan="16"');
        expect((html.match(/colspan="2" scope="colgroup"/g) || []).length).toBe(8);
        expect(html).toContain('其他（海巡）');
        expect(html).not.toContain('>船艇<');
        expect(html).not.toContain('>直昇機<');
        expect((html.match(/<td>/g) || []).length).toBe(20);
    });
    test('指定欄位保留警察船艇與國軍五種裝備，不出現其他單位', () => {
        const headers = ['鄉鎮市', '受困(人)', '搶救(人)', '送水(次)',
            '警察(人)', '警察(車)', '警察(船艇)', '義警(人)', '義警(車)',
            '民防(人)', '民防(車)', '國軍(人)', '國軍(車)', '國軍(船艇)', '國軍(直昇機)', '國軍(其他)'];
        const html = renderReportHtml(`| ${headers.join(' | ')} |\n| ${headers.map(() => '---').join(' | ')} |\n| 臺東市 | ${headers.slice(1).map(() => '0').join(' | ')} |`);
        expect(html).toContain('colspan="3" scope="colgroup">警察');
        expect(html).toContain('colspan="5" scope="colgroup">國軍');
        expect(html).toContain('直昇機');
        expect(html).not.toContain('消防');
        expect(html).not.toContain('海巡');
    });
    test('人車裝備使用三層合併表頭，保留資料與其他欄', () => {
        const headers = ['鄉鎮市', '受困(人)', '搶救(人)', '送水(次)',
            ...['消防', '義消', '民間', '警察', '義警', '民防', '國軍'].flatMap(x => [`${x}(人)`, `${x}(車)`]), '其他'];
        const md = `| ${headers.join(' | ')} |\n| ${headers.map(() => '---').join(' | ')} |\n| 臺東市 | ${headers.slice(1).map(() => '未提供').join(' | ')} |`;
        const html = renderReportHtml(md);
        expect(html).toContain('rowspan="3"');
        expect(html).toContain('colspan="15"');
        expect(html).toContain('民間救難團體');
        expect(html).toContain('rowspan="2" scope="col">其他');
        expect(html).toContain('臺東市');
        expect(html).toContain('未提供');
    });
    test('標題與表格渲染成 HTML 標籤', () => {
        const md = '# 處置報告\n\n| 測站 | 雨量 |\n|---|---|\n| 大武 | 120 |';
        const html = renderReportHtml(md);
        expect(html).toContain('<h1>');
        expect(html).toContain('<table>');
        expect(html).toContain('大武');
        expect(html).not.toContain('|---|');  // 原始表格語法不外露
    });

    test('script 區塊與 inline 事件屬性被濾除', () => {
        const md = '段落<script>alert(1)</script>\n\n<div onclick="alert(2)">點我</div>';
        const html = renderReportHtml(md);
        expect(html).not.toContain('<script');
        expect(html).not.toContain('alert(1)');
        expect(html).not.toContain('onclick');
    });

    test('空輸入回空字串（呼叫端據此走 fallback 文案）', () => {
        expect(renderReportHtml('')).toBe('');
        expect(renderReportHtml(undefined)).toBe('');
    });
});
