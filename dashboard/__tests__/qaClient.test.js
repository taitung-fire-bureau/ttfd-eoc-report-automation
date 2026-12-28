/**
 * features/qa/qaClient 映射測試（QA bot feature module 化重構）。
 * 鎖住「/api/qa 回應 → 聊天訊息物件」的四條映射：成功 / 拒答 / API 錯誤 / 連線失敗。
 * 這層原本內嵌在 QaWidget 的 ask() 裡，抽出後行為必須一致（含 askQa 永不丟例外）。
 */
import { askQa, sendFeedback, REFUSAL_TEXT, WELCOME_MESSAGE } from '../features/qa/qaClient';

function mockFetchOnce({ ok = true, json }) {
    global.fetch = jest.fn().mockResolvedValue({ ok, json: async () => json });
}

describe('features/qa/qaClient — askQa 回應映射', () => {
    afterEach(() => {
        delete global.fetch;
    });

    test('成功 → bot 訊息帶 answer / sources / degraded=false', async () => {
        mockFetchOnce({
            json: {
                success: true,
                result: {
                    ok: true,
                    matched: true,
                    answer: '請至 EMIC 2.0 首頁點選登入。（出處：第 3 頁）',
                    degraded: false,
                    sources: [{ slide: 3, title: '登入作業', snippet: '...', score: 0.9 }],
                },
            },
        });
        const msg = await askQa('如何登入 EMIC？');
        expect(msg).toEqual({
            role: 'bot',
            text: '請至 EMIC 2.0 首頁點選登入。（出處：第 3 頁）',
            degraded: false,
            sources: [{ slide: 3, title: '登入作業', snippet: '...', score: 0.9 }],
        });
        expect(global.fetch).toHaveBeenCalledWith('/api/qa', expect.objectContaining({
            method: 'POST',
            body: JSON.stringify({ question: '如何登入 EMIC？' }),
        }));
    });

    test('matched=false → 拒答話術，refused 標記', async () => {
        mockFetchOnce({
            json: {
                success: true,
                result: { ok: true, matched: false, answer: '', degraded: false, sources: [] },
            },
        });
        const msg = await askQa('晚餐吃什麼？');
        expect(msg.refused).toBe(true);
        expect(msg.text).toBe(REFUSAL_TEXT);
        expect(msg.sources).toEqual([]);
    });

    test('API 回非 2xx（如 504）→ error 訊息帶後端 error 文字', async () => {
        mockFetchOnce({
            ok: false,
            json: { success: false, error: 'QA 查詢逾時，請稍後再試' },
        });
        const msg = await askQa('如何登入？');
        expect(msg.error).toBe(true);
        expect(msg.text).toBe('QA 查詢逾時，請稍後再試');
    });

    test('fetch 拋例外（連線失敗）→ 不外拋，映射成 error 訊息', async () => {
        global.fetch = jest.fn().mockRejectedValue(new Error('network down'));
        const msg = await askQa('如何登入？');
        expect(msg.error).toBe(true);
        expect(msg.text).toContain('連線失敗');
        expect(msg.text).toContain('請稍後再試');
    });

    test('WELCOME_MESSAGE 形狀（首頁開窗第一句）', () => {
        expect(WELCOME_MESSAGE.role).toBe('bot');
        expect(WELCOME_MESSAGE.sources).toEqual([]);
        // 公開版問候語不寫出特定教材名稱（知識庫依機關自行匯入的教材而定）
        expect(WELCOME_MESSAGE.text).toContain('教育訓練教材');
    });
});

describe('features/qa/qaClient — sendFeedback', () => {
    afterEach(() => {
        delete global.fetch;
    });

    test('POST 出 rating + slides（由 sources 萃取），回 resp.ok', async () => {
        global.fetch = jest.fn().mockResolvedValue({ ok: true });
        const ok = await sendFeedback({
            question: 'q', rating: 'down', matched: true, degraded: false,
            sources: [{ slide: 5 }, { slide: 7 }],
        });
        expect(ok).toBe(true);
        expect(global.fetch).toHaveBeenCalledWith('/api/qa-feedback', expect.objectContaining({ method: 'POST' }));
        const body = JSON.parse(global.fetch.mock.calls[0][1].body);
        expect(body).toEqual({ question: 'q', rating: 'down', matched: true, degraded: false, slides: [5, 7] });
    });

    test('fetch 失敗 → 回 false，不丟例外', async () => {
        global.fetch = jest.fn().mockRejectedValue(new Error('down'));
        await expect(sendFeedback({ question: 'q', rating: 'up', sources: [] })).resolves.toBe(false);
    });
});
