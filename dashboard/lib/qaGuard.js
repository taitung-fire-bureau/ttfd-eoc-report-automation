// QA 併發 + rate limit 護欄（T3，DEVLOG-035）。
// 在 spawn-per-request 模型下，N 個同時請求 = N 個 Python 進程各載一份嵌入模型 →
// 記憶體線性爆掉。這裡用 module-level 計數做最小安全閥（單一 Next.js 進程足夠；
// 多 worker 部署時各自獨立，仍能擋掉單 worker 暴打）。
//
//   acquire(userKey) → { ok: true } 取得名額；{ ok: false, reason } 代表 busy / rate_limited
//   release()        → 釋放併發名額（呼叫端務必 try/finally 包住）
//
// 兩道限制：
//   1. 併發上限 QA_MAX_CONCURRENCY（預設 2）：同時在跑的查詢數
//   2. 每使用者每分鐘上限 QA_RATE_PER_MIN（預設 20）：滑動視窗

const MAX_CONCURRENCY = Number(process.env.QA_MAX_CONCURRENCY) || 2;
const RATE_PER_MIN = Number(process.env.QA_RATE_PER_MIN) || 20;
const WINDOW_MS = 60_000;

let inFlight = 0;
const userHits = new Map(); // userKey -> number[]（近一分鐘的請求時戳）

export function acquire(userKey) {
    const key = userKey || 'anon';
    const now = Date.now();

    // 1) rate limit（不佔併發名額，故先判）
    const recent = (userHits.get(key) || []).filter((t) => now - t < WINDOW_MS);
    if (recent.length >= RATE_PER_MIN) {
        userHits.set(key, recent);
        return { ok: false, reason: 'rate_limited' };
    }

    // 2) 併發上限（busy 不消耗 rate 配額）
    if (inFlight >= MAX_CONCURRENCY) {
        return { ok: false, reason: 'busy' };
    }

    recent.push(now);
    userHits.set(key, recent);
    inFlight += 1;
    return { ok: true };
}

export function release() {
    if (inFlight > 0) inFlight -= 1;
}

// 測試輔助：歸零所有狀態（單測之間互不污染）。
export function _reset() {
    inFlight = 0;
    userHits.clear();
}

export const _limits = { MAX_CONCURRENCY, RATE_PER_MIN, WINDOW_MS };
