import { publicMessage, publicError } from '../../lib/publicErrors';
import { withApiErrors, backendError, internalError, publicResponse } from '../../lib/apiErrors';
// /api/qa — 教育訓練 QA 機器人（DEVLOG-034）。
// 樣式對齊 workflow/start.js：登入驗證（任何角色可問）→ zod 驗 body →
// spawnPythonScriptAsync 跑 backend/scripts/qa_query.py（檢索 + LLM，stdin JSON）。
// KB 未建置 → 503 提示先跑 qa_ingest；查詢逾時 → 504；執行失敗 → 500。
import crypto from 'crypto';
import fs from 'fs';
import path from 'path';

import { getUserFromRequest } from '../../lib/auth';
import { QaBodySchema } from '../../schemas/ApiSchemas';
import { spawnPythonScriptAsync } from '../../lib/pythonRunner';
import { createLogger } from '../../lib/logger';
import { acquire, release } from '../../lib/qaGuard';
import { viaSidecar } from '../../lib/qaTransport';

const log = createLogger('api/qa');

// LLM 潤飾（Ollama / Gemini）最久可能跑數十秒；逾時即放棄並 kill 子程序。
const QA_TIMEOUT_MS = Number(process.env.QA_TIMEOUT_MS) || 60000;

// 稽核用問句指紋：只記長度 + hash + 前 80 字截斷預覽，不把完整問句寫進 log
// （手冊問句敏感度低，但比照「不存全文」紀律：日後若含個資也只外洩截斷片段）。
function questionAudit(question) {
    const q = question || '';
    return {
        questionLength: q.length,
        questionHash: crypto.createHash('sha256').update(q).digest('hex').slice(0, 12),
        questionPreview: q.slice(0, 80),
    };
}

async function handler(req, res) {
    const user = getUserFromRequest(req);
    if (!user) {
        return res.status(401).json(publicResponse({ success: false, ...publicMessage('Unauthorized') }));
    }

    if (req.method !== 'POST') {
        return res.status(405).json(publicResponse({ success: false, ...publicMessage('Method not allowed') }));
    }

    const parsed = QaBodySchema.safeParse(req.body);
    if (!parsed.success) {
        return res.status(400).json(publicResponse({ success: false, ...publicMessage('Invalid request body') }));
    }

    const startedAt = Date.now();
    const audit = { user: user.username || user.id, ...questionAudit(parsed.data.question) };

    const scriptPath = path.join(process.cwd(), '..', 'backend', 'scripts', 'qa_query.py');
    const kbPath = path.join(process.cwd(), '..', 'backend', 'data', 'qa_kb.json');
    if (!fs.existsSync(kbPath)) {
        log.warn('qa kb missing', { ...audit, errorType: 'kb_missing', latencyMs: Date.now() - startedAt });
        return res.status(503).json(publicResponse({
            success: false,
            ...publicError(),
        }));
    }

    // 併發 / rate limit 護欄（T3）：擋住多人同時暴打導致每請求各載一份嵌入模型。
    const slot = acquire(audit.user);
    if (!slot.ok) {
        log.warn('qa throttled', { ...audit, errorType: slot.reason, latencyMs: Date.now() - startedAt });
        return res.status(429).json(publicResponse({
            success: false,
            ...publicMessage(slot.reason === 'rate_limited' ? '查詢過於頻繁，請稍後再試' : '系統忙碌中，請稍後再試'),
        }));
    }

    try {
        // T7：優先打常駐 sidecar（KB + 模型常駐記憶體，免冷啟動）；不可達才 fallback spawn。
        const sidecar = await viaSidecar(parsed.data.question);
        if (sidecar.ok) {
            const payload = sidecar.payload || {};
            if (!payload.ok) {
                log.error('qa sidecar failed', { ...audit, errorType: 'sidecar_error', source: 'sidecar', latencyMs: Date.now() - startedAt });
                return res.status(500).json(publicResponse({ success: false, ...backendError(payload) }));
            }
            log.info('qa answered', {
                ...audit,
                source: 'sidecar',
                matched: !!payload.matched,
                degraded: !!payload.degraded,
                slides: (payload.sources || []).map((s) => s.slide),
                latencyMs: Date.now() - startedAt,
            });
            return res.status(200).json(publicResponse({ success: true, result: payload }));
        }

        const result = await spawnPythonScriptAsync(
            scriptPath,
            { question: parsed.data.question },
            { timeoutMs: QA_TIMEOUT_MS },
        );
        if (result.timedOut) {
            log.warn('qa_query timeout', { ...audit, errorType: 'timeout', timeoutMs: QA_TIMEOUT_MS, latencyMs: Date.now() - startedAt });
            return res.status(504).json(publicResponse({
                success: false,
                ...publicMessage('QA 查詢逾時，請稍後再試'),
            }));
        }
        if (result.error) throw result.error;

        let payload;
        try {
            payload = JSON.parse(result.stdout || '{}');
        } catch (parseErr) {
            log.error('qa_query bad json', { ...audit, errorType: 'bad_json', status: result.status, latencyMs: Date.now() - startedAt });
            return res.status(500).json(publicResponse({ success: false, ...publicMessage('QA 查詢失敗') }));
        }
        if (result.status !== 0 || !payload.ok) {
            log.error('qa_query failed', { ...audit, errorType: 'nonzero_exit', status: result.status, latencyMs: Date.now() - startedAt });
            return res.status(500).json(publicResponse({
                success: false,
                ...backendError(payload),
            }));
        }

        // 成功：記檢索結果摘要（matched/降級/出處頁碼/耗時），刻意不記 answer 全文。
        // 標記 source:'spawn' 與 sidecar 路徑（source:'sidecar'）對照，方便排查兩路是否讀到不同 KB。
        log.info('qa answered', {
            ...audit,
            source: 'spawn',
            matched: !!payload.matched,
            degraded: !!payload.degraded,
            slides: (payload.sources || []).map((s) => s.slide),
            latencyMs: Date.now() - startedAt,
        });
        return res.status(200).json(publicResponse({ success: true, result: payload }));
    } catch (error) {
        log.error('QA error', { ...audit, errorType: 'exception', error: error.message, latencyMs: Date.now() - startedAt });
        return res.status(500).json(publicResponse({ success: false, ...internalError(error) }));
    } finally {
        release();
    }
}

export default withApiErrors(handler);
