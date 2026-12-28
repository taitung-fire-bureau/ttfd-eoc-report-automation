/**
 * lib/reportSources — A6 審核視窗「資料從哪來」還原（DEVLOG #3）。
 *
 * 背景：2026-05-27 composer 重構後，報告正文不再夾帶 [EVD-xxx] 後台代碼（不留機器感），
 * 改由 A5（_sources_from_chunks）把逐證據來源存進 draft_report.sources。
 * 審核者（A6）要判斷「這份報告的數字/段落從哪來」才敢核准 → 把這份 sources 在審核
 * 視窗還原成可讀清單。本模組為純函式，供 helpers/mapping 與 ReportSourcesPanel 共用。
 *
 * 來源項原始欄位（A5 _sources_from_chunks）：
 *   { evidence_id, source_path, summary, source?: SourceDescriptor }
 * 正規化後（camelCase + 人話化）：
 *   { evidenceId, sourcePath, summary, label, agent, sourceMode, sourceSystem }
 */

// source_path 關鍵字 → 人話化來源。命中順序：先 A1（氣象）再 A2（看板）。
const SOURCE_RULES = [
    { keywords: ['cwa', '氣象'], label: '中央氣象署', agent: 'A1' },
    { keywords: ['emic', 'era2_a3'], label: 'EMIC A3', agent: 'A2' },
    { keywords: ['ttfd', 'fire', '看板', 'rescue'], label: '災情看板', agent: 'A2' },
];

/**
 * 把 source_path 人話化成 { label, agent }。
 * 無法辨識 → 原樣標示（label=路徑、agent=''）；空值 → 「未標示來源」。
 */
export function humanizeSourcePath(sourcePath) {
    const raw = (sourcePath == null ? '' : String(sourcePath)).trim();
    if (!raw) return { label: '未標示來源', agent: '' };
    const lower = raw.toLowerCase();
    for (const rule of SOURCE_RULES) {
        if (rule.keywords.some((kw) => lower.includes(kw))) {
            return { label: rule.label, agent: rule.agent };
        }
    }
    return { label: raw, agent: '' };
}

/**
 * 從 draftReport-like 物件安全抽出正規化的來源清單。
 *
 * 容錯：null / 字串 / 無 sources / sources 非陣列 → 一律回 []（舊紀錄優雅降級）。
 * 過濾：evidenceId / sourcePath / summary 三者皆空的項目剔除。
 */
export function extractReportSources(report) {
    if (!report || typeof report !== 'object') return [];
    const list = Array.isArray(report.sources) ? report.sources : [];
    const out = [];
    for (const s of list) {
        if (!s || typeof s !== 'object') continue;
        const evidenceId = s.evidence_id == null ? '' : String(s.evidence_id);
        const sourcePath = s.source_path == null ? '' : String(s.source_path);
        const summary = s.summary == null ? '' : String(s.summary);
        const descriptor = s.source && typeof s.source === 'object' ? s.source : {};
        const sourceMode = descriptor.source_mode == null ? '' : String(descriptor.source_mode);
        const sourceSystem = descriptor.source_system == null ? '' : String(descriptor.source_system);
        if (!evidenceId && !sourcePath && !summary) continue; // 全空項剔除
        const { label, agent } = humanizeSourcePath(sourcePath);
        out.push({ evidenceId, sourcePath, summary, label, agent, sourceMode, sourceSystem });
    }
    return out;
}
