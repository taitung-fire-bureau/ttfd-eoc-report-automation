// 看板資料來源 badge 的呈現邏輯（純函式，供 PipelineHomeTemplate 與 Jest 共用）。
//
// boardSource 形狀（見 pages/index.js setBoardSource 各處）：
//   { sourceUsed: 'db'|'tsv'|'none', fallbackReason: string|null,
//     warning: string|null, latestReportAt: string|null }
// sourceUsed='none' 來自正式資料產報的看板補齊被跳過（enrich meta），
// warning 來自「應變中心判閉仍照常合併」的時效提醒（1150711 拍板：不擋、提醒＋記log）。

const SKIP_REASON_TEXT = {
    disabled: '看板補齊功能已停用（EOC_PIPELINE_BOARD_ENRICH=off）',
    board_data_unavailable: '看板資料庫與備援快照皆連不上',
    no_event_or_report: '看板無事件或報次',
    // 舊版 enrich（判閉即擋）的原因值；現行版不再產生，保留對照舊 Pipeline JSON 匯出。
    eoc_closed_or_stale: '應變中心已撤除或最新報次過舊',
};

/** 主 badge：資料來源（綠=DB 直連、黃=TSV 備援、灰=未合併）。無來源回 null。 */
export function boardSourceBadge(boardSource) {
    if (!boardSource?.sourceUsed) return null;
    const { sourceUsed, fallbackReason } = boardSource;
    if (sourceUsed === 'db') {
        return {
            variant: 'live',
            label: '🟢 即時看板資料庫',
            title: '本次查詢直連看板主機資料庫，資料為即時狀態',
        };
    }
    if (sourceUsed === 'none') {
        return {
            variant: 'skipped',
            label: '⚪ 看板未合併',
            title: `本次產報未合併看板資料：${SKIP_REASON_TEXT[fallbackReason] || fallbackReason || '原因不明'}`,
        };
    }
    return {
        variant: 'fallback',
        label: '🟡 離線備份快照',
        title: `看板資料庫連線失敗，已退回本地備份快照（匯出時點資料，非即時）：${fallbackReason || '連線失敗'}`,
    };
}

/** 提醒 badge：時效（判閉仍合併）或出動人車空資料時顯示。無 warning 回 null。 */
export function boardWarningBadge(boardSource) {
    if (!boardSource?.warning) return null;
    const warning = boardSource.warning;
    // 出動人車空資料警告（2026-07-20 方案B）：label 換白話，避免誤標成時效問題。
    // 兩種警告並存（「；」串接）時以缺資料為主 label，完整內容都在 title。
    const label = warning.includes('人車出動') || warning.includes('EMIC')
        ? '⚠ 看板缺人車出動資料'
        : '⚠ 看板資料時效提醒';
    return { variant: 'warn', label, title: warning };
}
