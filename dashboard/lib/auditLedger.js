/**
 * 稽核帳本驗章結果解讀（DEVLOG-008，前端側）。
 *
 * 帳本完整性的「唯一真相來源」是 Python 的 hash chain 驗證
 * （backend/scripts/audit_ledger_verify.py）——本檔不重算雜湊，只負責把該 CLI 的
 * spawn 結果翻譯成 dashboard 能用的形狀，避免在 JS 重實作 SHA-256 canonical 序列化
 * 而與 Python 端產生微小差異導致誤判 BROKEN。
 *
 * CLI 契約（見 audit_ledger_verify.py）：
 *   - stdout：JSON {status, length, broken_at, reason, store_path}
 *   - exit code：OK / EMPTY → 0；BROKEN → 2；腳本層例外 → 1（僅 stderr，無 JSON）
 *   ⚠️ BROKEN 是「成功驗出竄改」的**正常結果**（exit 2），不可當成 spawn 失敗。
 */

export const LEDGER_OK = 'OK';
export const LEDGER_BROKEN = 'BROKEN';
export const LEDGER_EMPTY = 'EMPTY';

// UI 呈現用：狀態 → 中文標籤 + 色調。
const STATUS_META = {
    [LEDGER_OK]: { label: '完好', tone: 'ok', color: '#4ade80' },
    [LEDGER_BROKEN]: { label: '偵測到竄改', tone: 'broken', color: '#f87171' },
    [LEDGER_EMPTY]: { label: '空帳本（尚無事件）', tone: 'empty', color: '#94a3b8' },
};

export function ledgerStatusMeta(status) {
    return STATUS_META[status] || { label: status || '未知', tone: 'unknown', color: '#fbbf24' };
}

/**
 * 把 spawnSync 的回傳結果翻譯成 { ok, payload?, error? }。
 *
 * - spawn 本身失敗（result.error）          → ok:false
 * - exit 1 且無 stdout（腳本例外）           → ok:false（error 取 stderr）
 * - stdout 非合法 JSON                       → ok:false
 * - 其餘（含 OK / EMPTY / BROKEN）           → ok:true，payload 帶解析結果 + exitCode
 */
export function interpretLedgerVerifyResult(result) {
    if (!result || result.error) {
        return { ok: false, error: (result && result.error && result.error.message) || 'spawn 失敗：無法啟動驗章程序' };
    }

    const stdout = (result.stdout || '').trim();
    const stderr = (result.stderr || '').trim();

    // 腳本層例外：exit 1 且沒有 JSON 結果可解析
    if (result.status === 1 && !stdout) {
        return { ok: false, error: stderr || '驗章程序回報錯誤（exit 1）' };
    }

    let parsed;
    try {
        parsed = JSON.parse(stdout);
    } catch {
        return { ok: false, error: `驗章輸出無法解析：${stdout.slice(0, 200) || stderr || '(空)'}` };
    }

    return {
        ok: true,
        payload: {
            ...parsed,
            exitCode: typeof result.status === 'number' ? result.status : null,
        },
    };
}
