import { publicMessage } from '../../lib/publicErrors';
import { withApiErrors, publicResponse } from '../../lib/apiErrors';
import fs from 'fs';
import path from 'path';

import { getUserFromRequest } from '../../lib/auth';
import { atomicWriteFileSync } from '../../lib/atomicWrite';

const STORE_PATH = path.join(process.cwd(), 'data', 'report-state.json');
const ALLOWED_SOURCES = new Set(['real', 'mock', 'other']);

function normalizeSource(value) {
    const source = String(value || '').toLowerCase().trim();
    return ALLOWED_SOURCES.has(source) ? source : 'other';
}

function normalizeEvent(value) {
    const event = String(value || 'default').trim();
    return event ? event.slice(0, 200) : 'default';
}

function readStore() {
    try {
        if (!fs.existsSync(STORE_PATH)) return [];
        const parsed = JSON.parse(fs.readFileSync(STORE_PATH, 'utf-8'));
        return Array.isArray(parsed) ? parsed : [];
    } catch {
        return [];
    }
}

function writeStore(records) {
    atomicWriteFileSync(STORE_PATH, JSON.stringify(records, null, 2));
}

function coerceSeq(value) {
    const seq = Number(value);
    return Number.isInteger(seq) && seq > 0 && seq <= 9999 ? seq : null;
}

function publicRecord(record) {
    if (!record) return null;
    return {
        source: record.source,
        event: record.event,
        reportSeq: record.reportSeq,
        runId: record.runId || null,
        updatedAt: record.updatedAt,
        dStateVector: record.dStateVector || null,
    };
}

async function handler(req, res) {
    const user = getUserFromRequest(req);
    if (!user) {
        return res.status(401).json(publicResponse({ ok: false, ...publicMessage('Unauthorized') }));
    }

    if (req.method === 'GET') {
        const source = normalizeSource(req.query.source);
        const event = normalizeEvent(req.query.event);
        const reportSeq = coerceSeq(req.query.seq);
        if (!reportSeq) {
            return res.status(400).json(publicResponse({ ok: false, ...publicMessage('Invalid report seq') }));
        }

        const records = readStore();
        const found = records
            .filter((record) => (
                record.source === source
                && record.event === event
                && record.reportSeq === reportSeq
            ))
            .sort((a, b) => String(b.updatedAt).localeCompare(String(a.updatedAt)))[0];

        return res.status(200).json(publicResponse({ ok: true, found: Boolean(found), state: publicRecord(found) }));
    }

    if (req.method === 'POST') {
        const source = normalizeSource(req.body?.source);
        const event = normalizeEvent(req.body?.event);
        const reportSeq = coerceSeq(req.body?.reportSeq);
        const dStateVector = req.body?.dStateVector;

        if (!reportSeq || !dStateVector || typeof dStateVector !== 'object' || Array.isArray(dStateVector)) {
            return res.status(400).json(publicResponse({ ok: false, ...publicMessage('Invalid request body') }));
        }

        const now = new Date().toISOString();
        const record = {
            source,
            event,
            reportSeq,
            runId: typeof req.body?.runId === 'string' ? req.body.runId.slice(0, 200) : null,
            updatedAt: now,
            updatedBy: {
                id: user.id || null,
                username: user.username || null,
                role: user.role || null,
            },
            dStateVector,
        };

        const records = readStore()
            .filter((item) => !(item.source === source && item.event === event && item.reportSeq === reportSeq));
        records.unshift(record);
        writeStore(records.slice(0, 500));

        return res.status(200).json(publicResponse({ ok: true, state: publicRecord(record) }));
    }

    return res.status(405).json(publicResponse({ ok: false, ...publicMessage('Method not allowed') }));
}

export default withApiErrors(handler);
