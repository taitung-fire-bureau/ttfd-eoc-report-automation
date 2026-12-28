// QA 機器人 API client（2026-06-13 自 QaWidget 抽出，feature module 化）。
// 純函式：問題進、聊天訊息物件出——回應→訊息的映射與既有 QaWidget 行為一一對應，
// 不丟例外（連線失敗也映射成 error 訊息），方便 UI 層 await 後直接 append。

export const WELCOME_MESSAGE = {
    role: 'bot',
    text: '你好！我是教育訓練 QA 機器人，手冊範圍依機關匯入的教育訓練教材而定。輸入問題我會依手冊回答並附出處頁碼。',
    sources: [],
};

// 拒答話術（檢索分數低於門檻時後端回 matched=false）
export const REFUSAL_TEXT = '這題手冊裡沒有寫到，我不亂猜。建議向資深同仁或資通作業科確認。';

export const EOC_WELCOME_MESSAGE = {
    role: 'bot', sources: [],
    text: '你好！目前查詢 EOC 系統操作手冊，可問產報、查證、修訂與人工審核的操作。這裡不查即時災情，也不代為核准。EMIC 的問題請切換教材。',
};

export const UNIFIED_WELCOME_MESSAGE = {
    role: 'bot', sources: [],
    text: '你好！可直接詢問 EOC 系統操作或 EMIC 教育訓練，例如「Agent B 為什麼 FAIL？」或「EMIC 如何登入？」。我會查找對應教材並標示來源，不用切換。',
};

export async function askQa(question, collection = 'emic') {
    try {
        const resp = await fetch(collection === 'auto' ? '/api/qa-auto' : collection === 'eoc' ? '/api/qa-eoc' : '/api/qa', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ question }),
        });
        const data = await resp.json();
        if (!resp.ok || !data.success) {
            return {
                role: 'bot', error: true, sources: [],
                text: data.error || 'QA 服務暫時無法使用，請稍後再試。',
            };
        }
        const r = data.result;
        if (!r.matched) {
            return { role: 'bot', refused: true, sources: [], text: r.answer || REFUSAL_TEXT, collection: r.collection };
        }
        return {
            role: 'bot',
            text: r.answer,
            degraded: !!r.degraded,
            sources: r.sources || [],
            sourceVersion: r.source_version,
            collection: r.collection,
        };
    } catch (err) {
        return {
            role: 'bot', error: true, sources: [],
            text: '連線失敗，請稍後再試。',
        };
    }
}

// T8：送 👍/👎 回饋到審核佇列（POST /api/qa-feedback）。best-effort：
// 失敗不影響聊天、不丟例外；只送評價與出處頁碼，由 server 端把 question 雜湊存指紋。
export async function sendFeedback({ question, rating, matched, degraded, sources, collection, sourceVersion }) {
    try {
        const slides = (sources || []).map((s) => s.slide).filter((n) => typeof n === 'number');
        const resp = await fetch('/api/qa-feedback', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ question, rating, matched, degraded, slides, collection, sourceVersion }),
        });
        return resp.ok;
    } catch (err) {
        return false;
    }
}
