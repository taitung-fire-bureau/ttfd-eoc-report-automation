// 處置報告 Markdown 共用工具（DEVLOG-045）。
// cleanReportText 原 inline 於 pages/index.js（.doc 下載用），搬出供
// 首頁「報告預覽」渲染（PipelineHomeTemplate）與 .doc 下載共用。
import { marked, Renderer } from 'marked';

/** 清除 EVD 證據代碼與「參考來源」尾段（渲染/下載前的正文清理）。 */
export function cleanReportText(markdownText) {
    let text = String(markdownText || '');
    text = text.replace(/\s*\[EVD-[^\]]+\]/g, '');
    // 砍掉「參考來源」標題（含 ## / 純文字）起至文末
    text = text.replace(/\n#{0,6}\s*參考來源[\s\S]*$/m, '\n');
    return text.trimEnd();
}

// 薄防線：報告內容源自受控 pipeline（A5/composer/DB 產報），非任意使用者輸入；
// 仍在渲染前濾掉 script 區塊與 inline 事件屬性，避免上游意外夾帶。
function stripActiveHtml(html) {
    return String(html || '')
        .replace(/<script[\s\S]*?<\/script\s*>/gi, '')
        .replace(/\son\w+\s*=\s*"[^"]*"/gi, '')
        .replace(/\son\w+\s*=\s*'[^']*'/gi, '')
        .replace(/\son\w+\s*=\s*[^\s>]+/gi, '');
}

/** 報告 Markdown → 預覽用 HTML（清理正文 → marked 渲染 → 濾主動內容）。空輸入回 ''。 */
export function renderReportHtml(markdownText, { preserveBlankLines = false } = {}) {
    const cleaned = cleanReportText(markdownText);
    if (!cleaned) return '';
    const blank = count => '<div class="preview-blank-line" aria-label="空白行" style="height:1.8em">&nbsp;</div>'.repeat(Math.max(0, count));
    const options = { breaks: true };
    if (preserveBlankLines) {
        options.renderer = new Renderer();
        options.renderer.space = token => blank((token.raw.match(/\n/g) || []).length - 1);
    }
    const trailing = preserveBlankLines ? blank(((String(markdownText).match(/(?:\r?\n[ \t]*)+$/)?.[0] || '').match(/\n/g) || []).length - 1) : '';
    return dispatchTableHeaders(stripActiveHtml(marked.parse(cleaned, options))) + trailing;
}

// Presentation only: the source Markdown and numeric evidence positions stay unchanged.
export function dispatchTableHeaders(html) {
    return html.replace(/<table>\s*<thead>([\s\S]*?)<\/thead>/g, (whole, head) => {
        const cells = [...head.matchAll(/<th[^>]*>([\s\S]*?)<\/th>/g)].map(m => m[1]);
        if (cells.slice(0, 4).join('|') !== '鄉鎮市|受困(人)|搶救(人)|送水(次)' || ![16, 19, 20].includes(cells.length)) return whole;
        const labels = ['鄉鎮市', '受困人數<br>（人）', '搶救災民人數<br>（人）', '支援送水勤務<br>（次）'];
        let groups = '', units = '';
        for (let i = 4; i < cells.length;) {
            if (cells[i] === '其他') { groups += '<th rowspan="2" scope="col">其他</th>'; break; }
            const match = cells[i].match(/^(消防|義消|民間|警察|義警|民防|國軍|海巡)\((人|車|船艇|直昇機|其他)\)$/);
            if (!match) return whole;
            const name = match[1];
            let end = i;
            while (end < cells.length && cells[end].startsWith(`${name}(`)) {
                const unit = cells[end].match(/\((人|車|船艇|直昇機|其他)\)$/)?.[1];
                if (!unit) return whole;
                units += `<th scope="col">${unit}</th>`;
                end += 1;
            }
            const displayName = name === '民間' ? '民間救難團體' : name === '海巡' ? '其他（海巡）' : name;
            groups += `<th colspan="${end - i}" scope="colgroup">${displayName}</th>`;
            i = end;
        }
        const otherTextClass = cells.at(-1) === '其他' ? ' dispatch-other-text' : '';
        return `<table class="dispatch-report-table${otherTextClass}"><thead><tr>${labels.map(label => `<th rowspan="3" scope="col">${label}</th>`).join('')}<th colspan="${cells.length - 4}" scope="colgroup">出動救災人員裝備（人次、輛次、艘次、架次）</th></tr><tr>${groups}</tr><tr>${units}</tr></thead>`;
    });
}
