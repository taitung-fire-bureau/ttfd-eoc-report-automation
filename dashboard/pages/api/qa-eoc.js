import { publicMessage } from '../../lib/publicErrors';
import { withApiErrors, backendError, internalError, publicResponse } from '../../lib/apiErrors';
// Separate route prevents an older EMIC sidecar from answering EOC requests.
import path from 'path';
import { trustedServiceUrl } from '../../lib/trustedUrl';
import { getUserFromRequest } from '../../lib/auth';
import { QaBodySchema } from '../../schemas/ApiSchemas';
import { acquire, release } from '../../lib/qaGuard';
import { spawnPythonScriptAsync } from '../../lib/pythonRunner';
import { createLogger } from '../../lib/logger';

export function createScopedQaHandler(scope = 'eoc') {
// Never log the question itself: it may carry personal data (see qaPrivacy).
const log = createLogger(`api/qa-${scope}`);
return async function handler(req, res) {
    const user = getUserFromRequest(req);
    if (!user) return res.status(401).json(publicResponse({ success: false, ...publicMessage('Unauthorized') }));
    if (req.method !== 'POST') return res.status(405).json(publicResponse({ success: false, ...publicMessage('Method not allowed') }));
    const parsed = QaBodySchema.safeParse(req.body);
    if (!parsed.success) return res.status(400).json(publicResponse({ success: false, ...publicMessage('Invalid request body') }));
    const slot = acquire(user.username || user.id);
    if (!slot.ok) return res.status(429).json(publicResponse({ success: false, ...publicMessage('查詢過於頻繁或系統忙碌，請稍後再試') }));
    const timeoutMs = Number(process.env.QA_TIMEOUT_MS) || 60000;
    try {
        let payload;
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), timeoutMs);
        try {
            const headers = { 'Content-Type': 'application/json' };
            if (process.env.QA_SIDECAR_TOKEN) headers['x-qa-sidecar-token'] = process.env.QA_SIDECAR_TOKEN;
            const base = trustedServiceUrl(process.env.QA_SIDECAR_URL || 'http://127.0.0.1:8100');
            const response = await fetch(`${base.href.replace(/\/$/, '')}/qa/${scope}`, {
                method: 'POST', headers, body: JSON.stringify(parsed.data), signal: controller.signal, redirect: 'error',
            });
            if (response.ok) payload = await response.json();
            else if (response.status !== 404) return res.status(503).json(publicResponse({ success: false, ...publicMessage('EOC 教材服務未就緒，請稍後再試') }));
        } catch (error) {
            // A timed-out model call might still be running: do not duplicate it.
            if (controller.signal.aborted) return res.status(504).json(publicResponse({ success: false, ...publicMessage('QA 查詢逾時，請稍後再試') }));
            log.warn('qa sidecar unreachable, falling back to spawn', { scope, errorType: error?.name, message: error?.message });
        } finally { clearTimeout(timer); }
        if (!payload) {
            const result = await spawnPythonScriptAsync(
                path.join(process.cwd(), '..', 'backend', 'scripts', `qa_${scope}_query.py`),
                { question: parsed.data.question }, { timeoutMs },
            );
            if (result.timedOut) return res.status(504).json(publicResponse({ success: false, ...publicMessage('QA 查詢逾時，請稍後再試') }));
            if (result.error) throw result.error;
            if (result.status !== 0) throw new Error(result.stderr || 'Scoped QA failed');
            payload = JSON.parse(result.stdout);
        }
        if (!payload.ok || !(scope === 'auto' ? ['auto', 'emic', 'eoc'] : ['eoc']).includes(payload.collection)) throw new Error('Unexpected knowledge collection');
        return res.status(200).json(publicResponse({ success: true, result: payload }));
    } catch (error) {
        log.error('qa query failed', { scope, errorType: error?.name, message: error?.message });
        return res.status(error.code === 'PYTHON_CONFIGURATION_ERROR' ? 500 : 503).json(publicResponse({ success: false, ...internalError(error) }));
    } finally { release(); }
}
}
export default withApiErrors(createScopedQaHandler('eoc'));
