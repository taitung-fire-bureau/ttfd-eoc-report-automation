import { publicMessage } from '../../lib/publicErrors';
import { withApiErrors, publicResponse } from '../../lib/apiErrors';
// /api/qa-feedback — QA 👍/👎 回饋（T8，DEVLOG-035）。
// POST（登入即可送）：把評價寫進 data/qa_feedback.jsonl 審核佇列——
//   **只記錄，絕不改 KB / 不自動學習**。比照 questionAudit：question 只存 hash + 80 字預覽。
// GET（admin only）：列出近期 👎 回饋供人工檢視（下一版手冊/門檻調整的輸入）。
import crypto from 'crypto';
import fs from 'fs';
import path from 'path';

import { getUserFromRequest } from '../../lib/auth';
import { QaFeedbackBodySchema } from '../../schemas/ApiSchemas';
import { createLogger } from '../../lib/logger';
import { redactPii } from '../../lib/qaPrivacy';

const log = createLogger('api/qa-feedback');
const FEEDBACK_PATH = path.join(process.cwd(), 'data', 'qa_feedback.jsonl');

function readRecent(limit = 200) {
    if (!fs.existsSync(FEEDBACK_PATH)) return [];
    const lines = fs.readFileSync(FEEDBACK_PATH, 'utf-8').split('\n').filter(Boolean);
    const recs = [];
    for (const line of lines.slice(-limit)) {
        try {
            recs.push(JSON.parse(line));
        } catch (err) {
            // 跳過壞行，不讓單筆損壞擋住整份檢視
        }
    }
    return recs;
}

function handler(req, res) {
    const user = getUserFromRequest(req);
    if (!user) return res.status(401).json(publicResponse({ success: false, ...publicMessage('Unauthorized') }));

    // 管理員檢視：近期 👎 回饋（審核佇列）
    if (req.method === 'GET') {
        if (user.role !== 'admin') {
            return res.status(403).json(publicResponse({ success: false, ...publicMessage('權限不足，僅管理員可存取') }));
        }
        const all = readRecent(200);
        const down = all.filter((r) => r.rating === 'down');
        return res.status(200).json(publicResponse({
            success: true,
            total: all.length,
            downCount: down.length,
            items: down.slice(-50).reverse(),
        }));
    }

    if (req.method !== 'POST') {
        return res.status(405).json(publicResponse({ success: false, ...publicMessage('Method not allowed') }));
    }

    const parsed = QaFeedbackBodySchema.safeParse(req.body);
    if (!parsed.success) {
        return res.status(400).json(publicResponse({ success: false, ...publicMessage('Invalid request body') }));
    }

    const { rating, question, matched, degraded, slides } = parsed.data;
    const record = {
        ts: new Date().toISOString(),
        user: user.username || user.id,
        rating,
        collection: parsed.data.collection || 'emic',
        sourceVersion: parsed.data.sourceVersion || null,
        // hash 仍以原始 question 計算（同題聚合）；預覽則先遮罩 PII 再截斷，原文不落檔/不入 log。
        questionHash: crypto.createHash('sha256').update(question).digest('hex').slice(0, 12),
        questionPreview: redactPii(question).slice(0, 80),
        matched: matched === undefined ? null : !!matched,
        degraded: !!degraded,
        slides: Array.isArray(slides) ? slides : [],
    };

    try {
        fs.mkdirSync(path.dirname(FEEDBACK_PATH), { recursive: true });
        fs.appendFileSync(FEEDBACK_PATH, `${JSON.stringify(record)}\n`, 'utf-8');
        // 稽核 log 不記 questionPreview/answer 全文，只留 hash + 評價摘要。
        log.info('qa feedback', {
            user: record.user, rating, questionHash: record.questionHash,
            matched: record.matched, degraded: record.degraded, slides: record.slides,
        });
        return res.status(200).json(publicResponse({ success: true }));
    } catch (error) {
        log.error('qa feedback write failed', { error: error.message });
        return res.status(500).json(publicResponse({ success: false, ...publicMessage('回饋寫入失敗') }));
    }
}

export default withApiErrors(handler);
