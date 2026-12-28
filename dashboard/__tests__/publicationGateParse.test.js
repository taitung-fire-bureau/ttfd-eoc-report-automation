import { parsePublicationGateResponse, PROTOCOL_ERROR } from '../lib/publicationGate';

// 階段 6 code review M-01：
//
// 原本 `report-docx.js` 是 `JSON.parse(stdout)` 之後寫 `if (!gate.ok)`。那只擋 falsy，
// 所以合法 JSON 但型別錯的回應——`{"ok":"false"}`、`{"ok":1}`——會被當成授權成功。
// 這份測試守住「正面表列」：每一欄都要精確符合，否則一律拒絕。
//
// 另一個重點是**拒絕的分類**：協定錯誤（我聽不懂 CLI 在說什麼）是系統故障，
// 業務拒絕（CLI 明確說不能發）是承辦人可以自己處理的狀態。兩者不能混為一談，
// 否則不是叫人去按沒用的按鈕，就是讓人以為系統壞了而反覆重試。

const OK_SHA = 'a'.repeat(64);

function okPayload(overrides = {}) {
    return JSON.stringify({
        ok: true, action: 'check', runId: 'RUN-1',
        publishable: true, contentSha256: OK_SHA, approvedVersion: 1,
        ...overrides,
    });
}

const EXPECT = { runId: 'RUN-1', action: 'check' };

describe('parsePublicationGateResponse', () => {
    describe('放行', () => {
        test('完全符合協定的回應才放行', () => {
            const result = parsePublicationGateResponse(okPayload(), EXPECT);
            expect(result.ok).toBe(true);
            expect(result.gate.contentSha256).toBe(OK_SHA);
        });

        test('前後空白不影響解析', () => {
            expect(parsePublicationGateResponse(`\n  ${okPayload()}  \n`, EXPECT).ok).toBe(true);
        });
    });

    describe('型別混淆一律當協定錯誤（M-01 的核心）', () => {
        test.each([
            ['ok 是字串 "false"', { ok: 'false' }],
            ['ok 是字串 "true"', { ok: 'true' }],
            ['ok 是數字 1', { ok: 1 }],
            ['ok 是數字 0', { ok: 0 }],
            ['ok 是空物件', { ok: {} }],
            ['ok 缺漏', { ok: undefined }],
        ])('%s → 協定錯誤，不放行', (_label, override) => {
            const body = JSON.parse(okPayload());
            if (override.ok === undefined) delete body.ok;
            else body.ok = override.ok;

            const result = parsePublicationGateResponse(JSON.stringify(body), EXPECT);

            expect(result.ok).toBe(false);
            expect(result.reasonCode).toBe(PROTOCOL_ERROR);
            expect(result.protocolError).toBe(true);
        });

        test('ok:true 但 publishable:false 這種自相矛盾的回應要擋', () => {
            const result = parsePublicationGateResponse(
                okPayload({ publishable: false }), EXPECT,
            );
            expect(result.ok).toBe(false);
            expect(result.reasonCode).toBe(PROTOCOL_ERROR);
        });

        test.each([
            ['publishable 是字串', 'true'],
            ['publishable 是 1', 1],
            ['publishable 缺漏', undefined],
        ])('%s → 不放行', (_label, value) => {
            const body = JSON.parse(okPayload());
            if (value === undefined) delete body.publishable;
            else body.publishable = value;

            expect(parsePublicationGateResponse(JSON.stringify(body), EXPECT).ok).toBe(false);
        });

        test('放行卻沒帶 contentSha256 → 擋（H-01 的綁定在 Node 這端不能斷）', () => {
            const body = JSON.parse(okPayload());
            delete body.contentSha256;

            const result = parsePublicationGateResponse(JSON.stringify(body), EXPECT);

            expect(result.ok).toBe(false);
            expect(result.errorCode).toBe('INTERNAL_ERROR');
        });

        test('contentSha256 是空白字串也算缺漏', () => {
            expect(parsePublicationGateResponse(okPayload({ contentSha256: '   ' }), EXPECT).ok)
                .toBe(false);
        });
    });

    describe('回答的必須是我問的那一題', () => {
        test('runId 不符 → 擋（就算它說 ok:true，講的是別份報告）', () => {
            const result = parsePublicationGateResponse(
                okPayload({ runId: 'OTHER-RUN' }), EXPECT,
            );
            expect(result.ok).toBe(false);
            expect(result.reasonCode).toBe(PROTOCOL_ERROR);
            expect(result.errorCode).toBe('INTERNAL_ERROR');
        });

        test('action 不符 → 擋', () => {
            const result = parsePublicationGateResponse(
                okPayload({ action: 'publish' }), EXPECT,
            );
            expect(result.ok).toBe(false);
            expect(result.errorCode).toBe('INTERNAL_ERROR');
        });

        test('action 是未知動作 → 擋', () => {
            expect(parsePublicationGateResponse(okPayload({ action: 'render' }), EXPECT).ok)
                .toBe(false);
        });

        test('未指定期望值時仍要求 action/runId 欄位存在且型別正確', () => {
            const body = JSON.parse(okPayload());
            delete body.runId;
            expect(parsePublicationGateResponse(JSON.stringify(body), {}).ok).toBe(false);
        });
    });

    describe('壞輸出', () => {
        test.each([
            ['空字串', ''],
            ['非 JSON', 'not json at all'],
            ['JSON null', 'null'],
            ['JSON 陣列', '[]'],
            ['JSON 數字', '42'],
            ['JSON 字串', '"ok"'],
        ])('%s → 協定錯誤', (_label, stdout) => {
            const result = parsePublicationGateResponse(stdout, EXPECT);
            expect(result.ok).toBe(false);
            expect(result.reasonCode).toBe(PROTOCOL_ERROR);
        });

        test('undefined stdout 不會爆例外', () => {
            expect(() => parsePublicationGateResponse(undefined, EXPECT)).not.toThrow();
        });
    });

    describe('業務拒絕與協定錯誤要分得開', () => {
        test('明確的業務拒絕標成 protocolError:false，並保留白話理由', () => {
            const result = parsePublicationGateResponse(JSON.stringify({
                ok: false, action: 'check', runId: 'RUN-1',
                reasonCode: 'NOT_APPROVED', errorType: 'business', errorCode: 'VALIDATION_ERROR', error: '本報尚未經人工核可。',
            }), EXPECT);

            expect(result.ok).toBe(false);
            expect(result.protocolError).toBe(false);
            expect(result.reasonCode).toBe('NOT_APPROVED');
            expect(result.error).toBe('本報尚未經人工核可。');
        });

        test('ok:false 但既沒 reasonCode 也沒訊息 → 當協定錯誤（無法對承辦人交代）', () => {
            const result = parsePublicationGateResponse(JSON.stringify({
                ok: false, action: 'check', runId: 'RUN-1',
            }), EXPECT);

            expect(result.reasonCode).toBe(PROTOCOL_ERROR);
        });

        test('任意 error 不得被視為業務拒絕或對外顯示', () => {
            const result = parsePublicationGateResponse(JSON.stringify({
                ok: false, action: 'check', runId: 'RUN-1', error: 'DB unavailable',
            }), EXPECT);

            expect(result.protocolError).toBe(true);
            expect(result.reasonCode).toBe(PROTOCOL_ERROR);
            expect(result.error).not.toContain('DB unavailable');
            expect(result.errorCode).toBe('INTERNAL_ERROR');
        });
    });
});
