// QA 來源 chip 顯示格式化（feature module 純函式，方便單測，不碰 DOM）。
// label：chip 可見文字（精簡）；title：hover tooltip（含 snippet 與相關度）。
// 全部欄位皆容錯：缺 title/snippet/score 不報錯。

export function formatSourceChip(source) {
    const s = source || {};
    const pageNumber = s.slide != null ? `第 ${s.slide} 頁` : '出處';
    const page = s.document_title ? `${s.document_title} · ${pageNumber}` : pageNumber;
    const label = s.title ? `📖 ${page}「${s.title}」` : `📖 ${page}`;

    const lines = [s.title ? `${page} · ${s.title}` : page];
    if (s.snippet) lines.push(s.snippet);
    if (s.source_version) lines.push(`教材版本 ${s.source_version.slice(0, 12)}`);
    if (typeof s.score === 'number') lines.push(`相關度 ${s.score.toFixed(2)}`);

    return { label, title: lines.join('\n') };
}
