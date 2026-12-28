// 氣象資料來源 badge 的呈現邏輯（DEVLOG-059，純函式，供 PipelineHomeTemplate 與 Jest 共用）。
//
// 介面刻意與 boardSourceBadge.js 一致（{ variant, label, title }），
// 前端樣式共用同一組 class。
//
// 輸入形狀＝ /api/data 的 dataStatus.a1（見 pages/api/data.js weatherStatusPayload）：
//   { status: 'ok'|'degraded'|'error',
//     rainfall: { status: 'ok'|'fallback'|'stale'|'unavailable', freshness, sourceMode,
//                 obsTime, ageMinutes, maxAgeMinutes, fallbackReason, error, warning },
//     wind: { ...同上 } }
//
// 三態的意義：
//   🟢 即時   ＝ 中央氣象署 API 當下取數成功
//   🟡 備援   ＝ API 取不到，改用事先存好的歷史觀測，且仍在新鮮度門檻內
//   🔴 過期／無 ＝ 備援超過門檻或根本沒有備援 → 一律轉人工確認，**不得冒充即時**

const ITEM_LABEL = { rainfall: '雨量', wind: '風速' };

// 嚴重度排序：越後面越嚴重，用來決定整體 badge 取哪一態。
const SEVERITY = ['ok', 'fallback', 'stale', 'unavailable'];

function formatAge(minutes) {
    if (minutes === null || minutes === undefined) return '時間不明';
    if (minutes >= 60) return `已 ${(minutes / 60).toFixed(1)} 小時`;
    return `已 ${Math.round(minutes)} 分鐘`;
}

function formatObsTime(obsTime) {
    if (!obsTime) return '時間不明';
    // 只取到分鐘，畫面不需要秒與時區尾巴。
    return String(obsTime).replace('T', ' ').slice(0, 16);
}

function worstItem(a1) {
    const items = ['rainfall', 'wind']
        .map((key) => [key, a1?.[key]])
        .filter(([, value]) => value && value.status);
    if (!items.length) return null;
    return items.reduce((worst, current) => (
        SEVERITY.indexOf(current[1].status) > SEVERITY.indexOf(worst[1].status) ? current : worst
    ));
}

/** 主 badge：氣象資料來源（綠=即時、黃=歷史備援、紅=過期或無備援）。無資料回 null。 */
export function cwaSourceBadge(a1) {
    const worst = worstItem(a1);
    if (!worst) return null;
    const [key, item] = worst;
    const name = ITEM_LABEL[key] || key;

    if (item.status === 'ok') {
        return {
            variant: 'live',
            label: '🟢 中央氣象署即時',
            title: '雨量與風速皆為中央氣象署即時觀測值',
        };
    }
    if (item.status === 'fallback') {
        return {
            variant: 'fallback',
            label: `🟡 氣象備援 ${formatObsTime(item.obsTime)}`,
            title: item.warning
                || `中央氣象署即時資料取得失敗，${name}已改用歷史觀測備援`
                   + `（資料時間 ${formatObsTime(item.obsTime)}，${formatAge(item.ageMinutes)}）`,
        };
    }
    if (item.status === 'stale') {
        return {
            variant: 'stale',
            label: '🔴 氣象資料過期',
            title: item.warning
                || `${name}備援資料時間 ${formatObsTime(item.obsTime)}（${formatAge(item.ageMinutes)}）`
                   + `已超過新鮮度門檻 ${item.maxAgeMinutes} 分，需人工確認，不得視為即時資料`,
        };
    }
    return {
        variant: 'stale',
        label: '🔴 氣象資料無法取得',
        title: item.warning
            || `${name}即時與備援皆不可用，參章欄位維持空白（不填入推估值），請人工確認`,
    };
}

/** 提醒 badge：只有一項降級、另一項仍即時時，說清楚是哪一項。無需提醒回 null。 */
export function cwaPartialBadge(a1) {
    const rainfall = a1?.rainfall?.status;
    const wind = a1?.wind?.status;
    if (!rainfall || !wind || rainfall === wind) return null;
    const degraded = rainfall === 'ok' ? '風速' : '雨量';
    const live = rainfall === 'ok' ? '雨量' : '風速';
    return {
        variant: 'warn',
        label: `⚠ 僅${degraded}降級`,
        title: `${live}為即時資料，${degraded}已降級；兩者資料時間不同，判讀請分開看`,
    };
}
