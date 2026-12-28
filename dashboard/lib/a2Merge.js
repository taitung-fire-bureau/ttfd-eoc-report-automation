// A2 災情雙源合併（DEVLOG-044）：呼叫端依共享 source policy 排好 preferred/supplemental，
// 本模組只負責逐分類 union，不自行宣告來源優先順序。
// 背景：災情看板網頁就是同顆 dspost DB 的前台（同源），正常情況網頁不會有 DB 沒有的
// 分類；union 是保險——DB 讀取異常缺分類時，網頁還能補上。

/**
 * union by category：同分類採 preferred，supplemental 獨有分類附加在後。
 */
export function mergeDisasters(preferredList, supplementalList, sourceNames = {}) {
    const preferred = Array.isArray(preferredList) ? preferredList : null;
    const supplemental = Array.isArray(supplementalList) ? supplementalList : null;
    const preferredSource = sourceNames.preferredSource || 'db';
    const supplementalSource = sourceNames.supplementalSource || 'web';
    if (!preferred && !supplemental) return { disasters: [], source: 'none' };
    if (!preferred) return { disasters: supplemental, source: supplementalSource };
    if (!supplemental || supplemental.length === 0) {
        return { disasters: preferred, source: preferredSource };
    }
    const preferredCategories = new Set(preferred.map((d) => d?.category).filter(Boolean));
    const extras = supplemental.filter(
        (d) => d?.category && !preferredCategories.has(d.category)
    );
    return {
        disasters: [...preferred, ...extras],
        source: extras.length
            ? `${preferredSource}+${supplementalSource}`
            : preferredSource,
    };
}

/** dataStatus.a2.source → 前端顯示文字。 */
export function a2SourceLabel(source) {
    return {
        db: '來源：看板資料庫',
        'db+web': '來源：看板資料庫＋網頁補缺',
        web: '來源：看板網頁（備援）',
    }[source] || null;
}
