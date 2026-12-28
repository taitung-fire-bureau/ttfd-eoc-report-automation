import crypto from 'crypto';
import fs from 'fs';
import path from 'path';

import downloadHandler from '../pages/api/board/download';
import { canCreateHitlSession, canPublishReport, getUserFromRequest } from '../lib/auth';
import { issueArtifactToken, verifyArtifactToken } from '../lib/artifactTokens';

// 階段 6 code review H-05：
//
// `/api/board/download` 原本收 `?path=<伺服器絕對路徑>`，只擋路徑穿越，權限只要
// `canCreateHitlSession`（含 editor）。結果是任何 editor 只要知道或猜到檔名，就能
// 下載別人的 reviewer 流程產出的正式 DOCX——**產出權限收緊了，交付權限還是寬的**。
//
// 這份測試守住兩件事：
//   1. 不再接受任意路徑，只認產出端簽發的憑證
//   2. 正式公文的交付權限 = 發布權限（不是建立 session 的權限）

jest.mock('../lib/auth', () => ({
    getUserFromRequest: jest.fn(),
    canCreateHitlSession: jest.fn(),
    canPublishReport: jest.fn(),
}));

function mockRes() {
    const res = {};
    res.status = jest.fn(() => res);
    res.json = jest.fn(() => res);
    res.setHeader = jest.fn();
    return res;
}

const ALLOWED_ROOT = path.resolve(process.cwd(), '..', '歷年處置報告_依事件');
const REAL_FILE = path.join(ALLOWED_ROOT, 'homepage', '_db_output', 'café_陳𠮷.docx');

// 測試用簽章金鑰：每次執行隨機產生，原始碼不留寫死的金鑰。
const TEST_SIGNING_KEY = crypto.randomBytes(32).toString('hex');
const OTHER_SIGNING_KEY = crypto.randomBytes(32).toString('hex');

describe('lib/artifactTokens', () => {
    const OLD_SECRET = process.env.JWT_SECRET;

    beforeEach(() => { process.env.JWT_SECRET = TEST_SIGNING_KEY; });
    afterAll(() => {
        if (OLD_SECRET === undefined) delete process.env.JWT_SECRET;
        else process.env.JWT_SECRET = OLD_SECRET;
    });

    test('簽發後可驗回同一份內容', () => {
        const token = issueArtifactToken({
            filePath: 'C:/tmp/a.docx', kind: 'official', runId: 'RUN-1', sha256: 'abc',
        });
        const verified = verifyArtifactToken(token);

        expect(verified).toMatchObject({
            ok: true, filePath: 'C:/tmp/a.docx', kind: 'official', runId: 'RUN-1', sha256: 'abc',
        });
    });

    test('改動 payload 就驗不過（這正是它取代裸路徑的理由）', () => {
        const token = issueArtifactToken({ filePath: 'C:/tmp/a.docx', kind: 'draft' });
        const [payload, signature] = token.split('.');
        const forged = Buffer.from(JSON.stringify({
            ...JSON.parse(Buffer.from(payload, 'base64').toString('utf-8')),
            p: 'C:/tmp/somebody-elses.docx',
        })).toString('base64').replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');

        expect(verifyArtifactToken(`${forged}.${signature}`).ok).toBe(false);
    });

    test('換了密鑰的憑證驗不過', () => {
        const token = issueArtifactToken({ filePath: 'C:/tmp/a.docx', kind: 'draft' });
        process.env.JWT_SECRET = OTHER_SIGNING_KEY;

        expect(verifyArtifactToken(token).ok).toBe(false);
    });

    test('逾期的憑證驗不過', () => {
        const token = issueArtifactToken({
            filePath: 'C:/tmp/a.docx', kind: 'draft', ttlMs: -1,
        });
        const verified = verifyArtifactToken(token);

        expect(verified.ok).toBe(false);
        expect(verified.error).toContain('逾期');
    });

    test.each([
        ['空字串', ''],
        ['沒有點號', 'abcdef'],
        ['只有簽章', '.sig'],
        ['非字串', null],
    ])('格式不正確的憑證（%s）一律拒絕', (_label, token) => {
        expect(verifyArtifactToken(token).ok).toBe(false);
    });

    test('未知的 kind 不能被簽發', () => {
        expect(() => issueArtifactToken({ filePath: 'C:/tmp/a.docx', kind: 'whatever' }))
            .toThrow();
    });
});

describe('/api/board/download 交付守門', () => {
    const OLD_SECRET = process.env.JWT_SECRET;

    beforeAll(() => {
        fs.mkdirSync(path.dirname(REAL_FILE), { recursive: true });
        fs.writeFileSync(REAL_FILE, 'fake docx bytes');
    });
    afterAll(() => {
        try { fs.unlinkSync(REAL_FILE); } catch (e) { /* ignore */ }
        if (OLD_SECRET === undefined) delete process.env.JWT_SECRET;
        else process.env.JWT_SECRET = OLD_SECRET;
    });

    beforeEach(() => {
        jest.clearAllMocks();
        process.env.JWT_SECRET = TEST_SIGNING_KEY;
        getUserFromRequest.mockReturnValue({ id: 'u1', username: 'reviewer1', role: 'reviewer' });
        canPublishReport.mockReturnValue(true);
        canCreateHitlSession.mockReturnValue(true);
    });

    test('未登入回 401', async () => {
        getUserFromRequest.mockReturnValue(null);
        const res = mockRes();
        await downloadHandler({ method: 'GET', query: {} }, res);
        expect(res.status).toHaveBeenCalledWith(401);
    });

    test('H-05：直接指定路徑不再被接受（舊的越權讀取方式）', async () => {
        const res = mockRes();
        await downloadHandler({ method: 'GET', query: { path: REAL_FILE } }, res);

        expect(res.status).toHaveBeenCalledWith(400);
        expect(res.json.mock.calls[0][0].error).toContain('下載憑證');
    });

    test('H-05：editor 拿到正式公文憑證仍不得下載（交付權限＝發布權限）', async () => {
        getUserFromRequest.mockReturnValue({ id: 'u2', username: 'ed', role: 'editor' });
        canPublishReport.mockReturnValue(false);
        canCreateHitlSession.mockReturnValue(true);
        const token = issueArtifactToken({ filePath: REAL_FILE, kind: 'official', runId: 'RUN-1' });

        const res = mockRes();
        await downloadHandler({ method: 'GET', query: { token } }, res);

        expect(res.status).toHaveBeenCalledWith(403);
        expect(res.json.mock.calls[0][0].error).toContain('沒有發布權限');
    });

    test('editor 可以下載自己產的未核可草稿', async () => {
        getUserFromRequest.mockReturnValue({ id: 'u2', username: 'ed', role: 'editor' });
        canPublishReport.mockReturnValue(false);
        canCreateHitlSession.mockReturnValue(true);
        const token = issueArtifactToken({ filePath: REAL_FILE, kind: 'draft' });

        const res = mockRes();
        const stream = { pipe: jest.fn() };
        jest.spyOn(fs, 'createReadStream').mockReturnValue(stream);
        await downloadHandler({ method: 'GET', query: { token } }, res);
        fs.createReadStream.mockRestore();

        expect(res.status).not.toHaveBeenCalledWith(403);
        expect(stream.pipe).toHaveBeenCalled();
    });

    test('reviewer 憑正式憑證可下載', async () => {
        const token = issueArtifactToken({ filePath: REAL_FILE, kind: 'official', runId: 'RUN-1' });
        const res = mockRes();
        const stream = { pipe: jest.fn() };
        jest.spyOn(fs, 'createReadStream').mockReturnValue(stream);

        await downloadHandler({ method: 'GET', query: { token } }, res);
        fs.createReadStream.mockRestore();

        expect(stream.pipe).toHaveBeenCalled();
        expect(res.setHeader).toHaveBeenCalledWith(
            'Content-Type',
            'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
        );
    });

    test('中文檔名交付：filename* 帶完整檔名，ASCII 保險絲仍分得出報次', async () => {
        // 正式檔名是「事件_第NN報_日期時刻_正式版_vN_辨識碼.docx」，含中文 →
        // 走 RFC 5987 的 `filename*`。`filename` 那一欄原本寫死 `download.docx`，
        // 真的被用到時每一報都會存成同一個檔名（正是這次要修的症狀）。
        const chineseFile = path.join(
            ALLOWED_ROOT, 'homepage', '_db_output',
            '康芮颱風_第03報_20241031-1800_正式版_v1_abcd1234.docx',
        );
        fs.writeFileSync(chineseFile, 'fake docx bytes');
        try {
            const token = issueArtifactToken({
                filePath: chineseFile, kind: 'official', runId: 'RUN-1',
            });
            const res = mockRes();
            const stream = { pipe: jest.fn() };
            jest.spyOn(fs, 'createReadStream').mockReturnValue(stream);

            await downloadHandler({ method: 'GET', query: { token } }, res);
            fs.createReadStream.mockRestore();

            const header = res.setHeader.mock.calls
                .find(([name]) => name === 'Content-Disposition')[1];
            expect(header).toContain(`filename*=UTF-8''${encodeURIComponent(path.basename(chineseFile))}`);
            expect(header).not.toContain('filename="download.docx"');
            // 保險絲檔名仍看得出報次、時刻與辨識碼
            expect(header).toContain('_03_20241031-1800_');
            expect(header).toContain('abcd1234');
        } finally {
            try { fs.unlinkSync(chineseFile); } catch (e) { /* ignore */ }
        }
    });

    test('P0-B：磁碟上的 bytes 與憑證裡的 SHA 不符 → 409，不得交付', async () => {
        // 情境：憑證簽發時檔案是 A，之後磁碟上那個檔名被換成 B
        //（並行 render 覆寫、或有人直接動檔案）。舊版完全不檢查，
        // 持舊憑證的人會下載到一份帳本沒記錄過的內容，畫面上看不出任何異常。
        const token = issueArtifactToken({
            filePath: REAL_FILE,
            kind: 'official',
            runId: 'RUN-1',
            sha256: 'a'.repeat(64),   // 與 REAL_FILE 實際內容不符
        });
        const res = mockRes();
        const stream = { pipe: jest.fn() };
        jest.spyOn(fs, 'createReadStream').mockReturnValue(stream);

        await downloadHandler({ method: 'GET', query: { token } }, res);
        fs.createReadStream.mockRestore();

        expect(res.status).toHaveBeenCalledWith(409);
        expect(stream.pipe).not.toHaveBeenCalled();
        // 這是寫給承辦人的處理指引（重新產生、必要時找管理員稽核），不是系統錯誤。
        expect(res.json.mock.calls[0][0]).toMatchObject({ errorType: 'business' });
        expect(res.json.mock.calls[0][0].error).toContain('請重新產生檔案');
    });

    test('逾期憑證回 400，並告訴使用者要重新產生檔案（不是通用的系統錯誤）', async () => {
        const token = issueArtifactToken({ filePath: REAL_FILE, kind: 'draft', ttlMs: -1 });
        const res = mockRes();

        await downloadHandler({ method: 'GET', query: { token } }, res);

        expect(res.status).toHaveBeenCalledWith(400);
        expect(res.json.mock.calls[0][0]).toMatchObject({ errorType: 'business' });
        expect(res.json.mock.calls[0][0].error).toContain('逾期');
    });

    test('P0-B：SHA 相符時照常交付', async () => {
        const actual = crypto.createHash('sha256')
            .update(fs.readFileSync(REAL_FILE)).digest('hex');
        const token = issueArtifactToken({
            filePath: REAL_FILE, kind: 'official', runId: 'RUN-1', sha256: actual,
        });
        const res = mockRes();
        const stream = { pipe: jest.fn() };
        jest.spyOn(fs, 'createReadStream').mockReturnValue(stream);

        await downloadHandler({ method: 'GET', query: { token } }, res);
        fs.createReadStream.mockRestore();

        expect(stream.pipe).toHaveBeenCalled();
    });

    test('憑證指向報告根目錄之外時仍被路徑白名單擋下（第二道）', async () => {
        const token = issueArtifactToken({
            filePath: path.resolve(process.cwd(), '..', 'package.docx'), kind: 'official',
        });
        const res = mockRes();

        await downloadHandler({ method: 'GET', query: { token } }, res);

        expect(res.status).toHaveBeenCalledWith(400);
        expect(res.json.mock.calls[0][0].error).toBe('Invalid path');
    });

    test('偽造簽章的憑證回 400', async () => {
        const res = mockRes();
        await downloadHandler({ method: 'GET', query: { token: 'eyJ4IjoxfQ.forged' } }, res);
        expect(res.status).toHaveBeenCalledWith(400);
    });

    test('非 GET 回 405', async () => {
        const res = mockRes();
        await downloadHandler({ method: 'POST', query: {} }, res);
        expect(res.status).toHaveBeenCalledWith(405);
    });
});
