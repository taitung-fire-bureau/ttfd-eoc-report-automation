/**
 * /api/qa-feedback 測試（T8，DEVLOG-035）。
 * 鎖住：未登入 401；POST 登入 → 200 寫一筆且不存 question 全文；壞 body 400；
 *       GET 非 admin 403；GET admin → 只回 👎、帶 downCount。
 * fs.appendFileSync/readFileSync 以 spyOn 控制，不碰真檔。
 */
import crypto from 'crypto';
import fs from 'fs';

import handler from '../pages/api/qa-feedback';
import { getUserFromRequest } from '../lib/auth';

jest.mock('../lib/logger', () => ({
    createLogger: () => ({ info: jest.fn(), warn: jest.fn(), error: jest.fn(), debug: jest.fn() }),
}));
jest.mock('../lib/auth', () => {
    const actual = jest.requireActual('../lib/auth');
    return { __esModule: true, ...actual, getUserFromRequest: jest.fn() };
});

function mockRes() {
    const res = {};
    res.status = jest.fn(() => res);
    res.json = jest.fn(() => res);
    return res;
}

describe('/api/qa-feedback', () => {
    let appendSpy;
    let mkdirSpy;
    let existsSpy;
    let readSpy;

    beforeEach(() => {
        jest.clearAllMocks();
        appendSpy = jest.spyOn(fs, 'appendFileSync').mockImplementation(() => {});
        mkdirSpy = jest.spyOn(fs, 'mkdirSync').mockImplementation(() => {});
        existsSpy = jest.spyOn(fs, 'existsSync').mockReturnValue(false);
        readSpy = jest.spyOn(fs, 'readFileSync').mockReturnValue('');
    });
    afterEach(() => {
        appendSpy.mockRestore();
        mkdirSpy.mockRestore();
        existsSpy.mockRestore();
        readSpy.mockRestore();
    });

    test('未登入 → 401，不寫檔', () => {
        getUserFromRequest.mockReturnValue(null);
        const res = mockRes();
        handler({ method: 'POST', body: { rating: 'down', question: 'x' } }, res);
        expect(res.status).toHaveBeenCalledWith(401);
        expect(appendSpy).not.toHaveBeenCalled();
    });

    test('POST 登入 → 200 寫一筆，記錄不含 question 全文鍵', () => {
        getUserFromRequest.mockReturnValue({ username: 'u', role: 'editor' });
        const res = mockRes();
        handler({ method: 'POST', body: { rating: 'down', question: '如何登入 EMIC 系統', matched: true, degraded: false, slides: [5] } }, res);
        expect(res.status).toHaveBeenCalledWith(200);
        expect(appendSpy).toHaveBeenCalledTimes(1);
        const rec = JSON.parse(appendSpy.mock.calls[0][1].trim());
        expect(rec.rating).toBe('down');
        expect(rec.questionHash).toHaveLength(12);
        expect(rec.slides).toEqual([5]);
        expect(rec.question).toBeUndefined(); // 只存 hash + preview，不存全文鍵
    });

    test('questionPreview 遮罩 email/電話/身分證/密碼片語，且 hash 仍以原文計算', () => {
        getUserFromRequest.mockReturnValue({ username: 'u', role: 'editor' });
        const raw = '我的信箱 abc.def@example.com.tw 手機 0912-345-678 身分證 A123456789 密碼是 hunter2 請協助';
        const res = mockRes();
        handler({ method: 'POST', body: { rating: 'down', question: raw } }, res);
        expect(res.status).toHaveBeenCalledWith(200);
        const rec = JSON.parse(appendSpy.mock.calls[0][1].trim());

        // 預覽不含任何原始 PII 片段
        expect(rec.questionPreview).not.toContain('abc.def@example.com.tw');
        expect(rec.questionPreview).not.toContain('0912-345-678');
        expect(rec.questionPreview).not.toContain('A123456789');
        expect(rec.questionPreview).not.toContain('hunter2');
        // 已替換為遮罩標記
        expect(rec.questionPreview).toContain('[email]');
        expect(rec.questionPreview).toContain('[電話]');
        expect(rec.questionPreview).toContain('[身分證]');
        expect(rec.questionPreview).toContain('密碼[已遮蔽]');

        // hash 仍以「原始 question」計算，確保同題聚合不受遮罩影響
        const expectedHash = crypto.createHash('sha256').update(raw).digest('hex').slice(0, 12);
        expect(rec.questionHash).toBe(expectedHash);
    });

    test('壞 body（rating 非法）→ 400，不寫檔', () => {
        getUserFromRequest.mockReturnValue({ username: 'u', role: 'editor' });
        const res = mockRes();
        handler({ method: 'POST', body: { rating: 'meh' } }, res);
        expect(res.status).toHaveBeenCalledWith(400);
        expect(appendSpy).not.toHaveBeenCalled();
    });

    test('GET 非 admin → 403', () => {
        getUserFromRequest.mockReturnValue({ username: 'u', role: 'editor' });
        const res = mockRes();
        handler({ method: 'GET' }, res);
        expect(res.status).toHaveBeenCalledWith(403);
    });

    test('GET admin → 200，只回 👎 並帶 downCount', () => {
        getUserFromRequest.mockReturnValue({ username: 'a', role: 'admin' });
        existsSpy.mockReturnValue(true);
        readSpy.mockReturnValue([
            JSON.stringify({ rating: 'up', questionPreview: 'a', slides: [1] }),
            JSON.stringify({ rating: 'down', questionPreview: 'b', slides: [2] }),
        ].join('\n'));
        const res = mockRes();
        handler({ method: 'GET' }, res);
        expect(res.status).toHaveBeenCalledWith(200);
        const body = res.json.mock.calls[0][0];
        expect(body.total).toBe(2);
        expect(body.downCount).toBe(1);
        expect(body.items[0].questionPreview).toBe('b');
    });
});
