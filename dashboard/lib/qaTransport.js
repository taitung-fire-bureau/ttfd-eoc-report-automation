// QA transport（T7，DEVLOG-035）：優先打常駐 sidecar，不可達 → fallback 現行 spawn。
// viaSidecar 永不丟例外：連不上 / 逾時 / 非 2xx 一律回 { ok:false, unreachable:true }，
// 讓 /api/qa 乾淨地走 fallback。spawn 路徑完全保留（零停機切換）。
import { spawnPythonScriptAsync } from './pythonRunner';
import { trustedServiceUrl } from './trustedUrl';
import { createLogger } from './logger';

const log = createLogger('qaTransport');
const SIDECAR_TIMEOUT_MS = Number(process.env.QA_SIDECAR_TIMEOUT_MS) || 8000;

// sidecar 內部鑑權：QA_SIDECAR_TOKEN 有設才帶 x-qa-sidecar-token（讀 call-time env，
// 未設 → 不帶 header，維持開發體驗、也不破壞既有測試）。
function sidecarHeaders() {
    const headers = { 'Content-Type': 'application/json' };
    const token = process.env.QA_SIDECAR_TOKEN;
    if (token) headers['x-qa-sidecar-token'] = token;
    return headers;
}

// 回傳 { ok:true, payload } 或 { ok:false, unreachable:true }
export async function viaSidecar(question, { timeoutMs = SIDECAR_TIMEOUT_MS } = {}) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
        const base = trustedServiceUrl(process.env.QA_SIDECAR_URL || 'http://127.0.0.1:8100');
        const resp = await fetch(`${base.href.replace(/\/$/, '')}/qa`, {
            method: 'POST',
            headers: sidecarHeaders(),
            body: JSON.stringify({ question }),
            signal: controller.signal,
            redirect: 'error',
        });
        if (!resp.ok) return { ok: false, unreachable: true };
        const payload = await resp.json();
        return { ok: true, payload };
    } catch (err) {
        log.warn('QA sidecar rejected or unavailable; using spawn fallback', err);
        // ECONNREFUSED（sidecar 沒開）/ AbortError（逾時）/ JSON 壞掉都歸為 unreachable
        return { ok: false, unreachable: true };
    } finally {
        clearTimeout(timer);
    }
}

// fallback：跑既有 qa_query.py（形狀同 spawnPythonScriptAsync）。
export async function viaSpawn(question, scriptPath, { timeoutMs } = {}) {
    return spawnPythonScriptAsync(scriptPath, { question }, { timeoutMs });
}
