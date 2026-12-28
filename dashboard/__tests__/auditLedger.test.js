/**
 * 稽核帳本驗章結果解讀測試（DEVLOG-008）。
 * 重點：BROKEN（exit 2）是「成功驗出竄改」的正常結果，不可當 spawn 失敗。
 */
import {
    interpretLedgerVerifyResult,
    ledgerStatusMeta,
    LEDGER_OK,
    LEDGER_BROKEN,
    LEDGER_EMPTY,
} from '../lib/auditLedger';

function spawn({ status = 0, stdout = '', stderr = '', error = null } = {}) {
    return { status, stdout, stderr, error };
}

describe('interpretLedgerVerifyResult', () => {
    test('OK：exit 0 + JSON → ok，payload 帶 status/length/exitCode', () => {
        const r = interpretLedgerVerifyResult(spawn({
            status: 0,
            stdout: '{"status":"OK","length":3,"broken_at":null,"reason":null,"store_path":"/x/audit-ledger.json"}',
        }));
        expect(r.ok).toBe(true);
        expect(r.payload.status).toBe(LEDGER_OK);
        expect(r.payload.length).toBe(3);
        expect(r.payload.exitCode).toBe(0);
    });

    test('EMPTY：exit 0 + 空帳本 → ok', () => {
        const r = interpretLedgerVerifyResult(spawn({
            status: 0, stdout: '{"status":"EMPTY","length":0,"broken_at":null,"reason":null}',
        }));
        expect(r.ok).toBe(true);
        expect(r.payload.status).toBe(LEDGER_EMPTY);
    });

    test('BROKEN：exit 2 仍是有效結果（成功驗出竄改），ok:true', () => {
        const r = interpretLedgerVerifyResult(spawn({
            status: 2,
            stdout: '{"status":"BROKEN","broken_at":2,"reason":"entry_hash 不符（內容被竄改）：seq=2"}',
        }));
        expect(r.ok).toBe(true);
        expect(r.payload.status).toBe(LEDGER_BROKEN);
        expect(r.payload.broken_at).toBe(2);
        expect(r.payload.exitCode).toBe(2);
    });

    test('腳本例外：exit 1 + 無 stdout → ok:false，error 取 stderr', () => {
        const r = interpretLedgerVerifyResult(spawn({
            status: 1, stdout: '', stderr: 'audit ledger store is invalid JSON',
        }));
        expect(r.ok).toBe(false);
        expect(r.error).toMatch(/invalid JSON/);
    });

    test('spawn 本身失敗（result.error）→ ok:false', () => {
        const r = interpretLedgerVerifyResult(spawn({ error: new Error('ENOENT: python not found') }));
        expect(r.ok).toBe(false);
        expect(r.error).toMatch(/ENOENT/);
    });

    test('stdout 非合法 JSON → ok:false', () => {
        const r = interpretLedgerVerifyResult(spawn({ status: 0, stdout: 'Traceback...not json' }));
        expect(r.ok).toBe(false);
        expect(r.error).toMatch(/無法解析/);
    });

    test('null result → ok:false（不爆）', () => {
        expect(interpretLedgerVerifyResult(null).ok).toBe(false);
    });
});

describe('ledgerStatusMeta', () => {
    test('已知狀態給中文標籤 + 色', () => {
        expect(ledgerStatusMeta(LEDGER_OK).label).toBe('完好');
        expect(ledgerStatusMeta(LEDGER_BROKEN).tone).toBe('broken');
        expect(ledgerStatusMeta(LEDGER_EMPTY).color).toBeTruthy();
    });
    test('未知狀態降級', () => {
        expect(ledgerStatusMeta('WAT').tone).toBe('unknown');
    });
});
