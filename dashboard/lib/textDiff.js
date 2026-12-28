// lib/textDiff.js — 報告「修改前後」逐行對比工具（無外部相依）。
//
// 用途：A6 人工審核選「修改」時，把改前原稿(before)與改後版本(after)
// 以行為單位做 LCS diff，標出哪幾段被新增/刪除，達成「看得出來改了哪些區域」。
// 回傳的 segments 由 UI（ReviewsTab）上色呈現；summary 供摘要顯示。

/**
 * 把報告正規化成純文字。draftReport 可能是字串或 { body } 物件。
 * @param {string|object|null|undefined} report
 * @returns {string}
 */
export function toReportText(report) {
    if (report === null || report === undefined) return '';
    if (typeof report === 'string') return report;
    if (typeof report === 'object') return String(report.body ?? '');
    return String(report);
}

/**
 * 逐行 LCS diff。
 * @param {string|object} before 改前原稿
 * @param {string|object} after  改後版本
 * @returns {{ segments: Array<{type:'equal'|'added'|'removed', text:string}>,
 *            summary: { added:number, removed:number, unchanged:number } }}
 */
export function diffReportLines(before, after) {
    const a = toReportText(before).split('\n');
    const b = toReportText(after).split('\n');
    const n = a.length;
    const m = b.length;

    // dp[i][j] = a[i:] 與 b[j:] 的最長共同子序列長度
    const dp = Array.from({ length: n + 1 }, () => new Array(m + 1).fill(0));
    for (let i = n - 1; i >= 0; i--) {
        for (let j = m - 1; j >= 0; j--) {
            dp[i][j] = a[i] === b[j]
                ? dp[i + 1][j + 1] + 1
                : Math.max(dp[i + 1][j], dp[i][j + 1]);
        }
    }

    const segments = [];
    let i = 0;
    let j = 0;
    while (i < n && j < m) {
        if (a[i] === b[j]) {
            segments.push({ type: 'equal', text: a[i] });
            i++;
            j++;
        } else if (dp[i + 1][j] >= dp[i][j + 1]) {
            segments.push({ type: 'removed', text: a[i] });
            i++;
        } else {
            segments.push({ type: 'added', text: b[j] });
            j++;
        }
    }
    while (i < n) { segments.push({ type: 'removed', text: a[i] }); i++; }
    while (j < m) { segments.push({ type: 'added', text: b[j] }); j++; }

    const summary = { added: 0, removed: 0, unchanged: 0 };
    for (const seg of segments) {
        if (seg.type === 'added') summary.added++;
        else if (seg.type === 'removed') summary.removed++;
        else summary.unchanged++;
    }

    return { segments, summary };
}
