import { UserFacingError } from './publicErrors';
/**
 * Ticket store — JS side reader/writer for tickets.json.
 *
 * 與 backend/services/ticket_store.py 共用同一份 JSON 檔（單一真實來源）。
 * Python 寫 / JS 讀寫均符合相同 schema。
 *
 * Schema：
 *  list of Ticket {
 *    id, source, status, run_id, severity, class_, title, description,
 *    error_codes[], evidence_ids[], assignees[], fix_actions[],
 *    created_at, updated_at, closed_at
 *  }
 *
 * 對應 docs/technical/exception_ticket_system.md 之 5 status / 6 action_type 規則。
 */
import fs from 'fs';
import path from 'path';
import { atomicWriteFileSync } from './atomicWrite';
import { createLogger } from './logger';
import { resolveConfiguredPath } from './safePath';

const log = createLogger('ticketStore');

// 環境變數 TICKET_STORE_PATH 可覆寫（測試隔離用）；值須通過 safePath 的字元白名單。
const TICKET_STORE_PATH = resolveConfiguredPath(
    'TICKET_STORE_PATH',
    path.join(process.cwd(), 'data', 'tickets.json'),
);

// ── 跨語言共用常數（audit §3.4）─────────────────────────────
// 與 backend/services/ticket_store.py 共讀同一份 shared_constants.json
// 修改規則：改 JSON → 兩端自動同步。**禁止只改一端**。
const _SHARED_CONSTANTS_PATH = path.join(
    process.cwd(), '..', 'backend', 'config', 'shared_constants.json',
);

function loadSharedConstants() {
    try {
        const txt = fs.readFileSync(_SHARED_CONSTANTS_PATH, 'utf-8');
        return JSON.parse(txt);
    } catch (e) {
        log.error('shared_constants.json 讀取失敗，採 fallback', { reason: e.message });
        return {
            ticket: {
                sla_hours: { P1: 2.0, P2: 8.0, P3: 48.0, P4: 168.0 },
                status_flow: {
                    rules: {
                        open: { assign: 'in_progress', refetch: 'in_progress', correct: 'in_progress' },
                        in_progress: { refetch: 'in_progress', correct: 'fixed', verify: 'verified' },
                        fixed: { verify: 'verified' },
                        verified: { release_gate: 'closed' },
                    },
                    stages: ['open', 'in_progress', 'fixed', 'verified', 'closed'],
                },
                fix_action_types: ['assign', 'refetch', 'correct', 'verify', 'release_gate', 'comment'],
            },
        };
    }
}

const _SHARED = loadSharedConstants();

const TICKET_STATUSES = _SHARED.ticket.status_flow.stages;
const FIX_ACTION_TYPES = _SHARED.ticket.fix_action_types;
const STATUS_RULES = _SHARED.ticket.status_flow.rules;
const SLA_HOURS = _SHARED.ticket.sla_hours;

export function computeSlaDue(severity, createdAtIso) {
    const hours = SLA_HOURS[severity];
    if (hours === undefined || !createdAtIso) return null;
    const created = new Date(createdAtIso);
    if (Number.isNaN(created.getTime())) return null;
    return new Date(created.getTime() + hours * 3600_000).toISOString();
}

export function isTicketOverdue(ticket, now = new Date()) {
    if (!ticket || ticket.status === 'closed' || !ticket.created_at) return false;
    const hours = SLA_HOURS[ticket.severity];
    if (hours === undefined) return false;
    const created = new Date(ticket.created_at);
    if (Number.isNaN(created.getTime())) return false;
    return now.getTime() > created.getTime() + hours * 3600_000;
}

function ensureFile() {
    const dataDir = path.dirname(TICKET_STORE_PATH);
    if (!fs.existsSync(dataDir)) {
        fs.mkdirSync(dataDir, { recursive: true });
    }
    if (!fs.existsSync(TICKET_STORE_PATH)) {
        fs.writeFileSync(TICKET_STORE_PATH, '[]');
    }
}

export function readTickets() {
    ensureFile();
    try {
        const parsed = JSON.parse(fs.readFileSync(TICKET_STORE_PATH, 'utf-8'));
        return Array.isArray(parsed) ? parsed : [];
    } catch {
        return [];
    }
}

function writeTickets(tickets) {
    ensureFile();
    atomicWriteFileSync(TICKET_STORE_PATH, JSON.stringify(tickets, null, 2));
}

export function listTickets({ status, source, runId, classCode } = {}) {
    let all = readTickets();
    if (status) all = all.filter((t) => t.status === status);
    if (source) all = all.filter((t) => t.source === source);
    if (runId) all = all.filter((t) => t.run_id === runId);
    if (classCode) all = all.filter((t) => t.class_ === classCode);
    // 排序：最新 created_at 在前
    return all.sort(
        (a, b) => (b.created_at || '').localeCompare(a.created_at || '')
    );
}

export function getTicketById(id) {
    return readTickets().find((t) => t.id === id) || null;
}

function nextStatusFor(current, actionType) {
    return STATUS_RULES[current]?.[actionType] || current || 'open';
}

export function appendFixAction(ticketId, { action_type, actor, description, evidence_before, evidence_after }) {
    if (!FIX_ACTION_TYPES.includes(action_type)) {
        throw new UserFacingError(`Unknown action_type: ${action_type}`);
    }
    const tickets = readTickets();
    const idx = tickets.findIndex((t) => t.id === ticketId);
    if (idx === -1) return null;

    const now = new Date().toISOString();
    const ticket = tickets[idx];
    ticket.fix_actions = ticket.fix_actions || [];
    ticket.fix_actions.push({
        action_type,
        actor: actor || '',
        description: description || '',
        timestamp: now,
        evidence_before: evidence_before || null,
        evidence_after: evidence_after || null,
    });
    ticket.updated_at = now;
    ticket.status = nextStatusFor(ticket.status, action_type);
    if (ticket.status === 'closed') {
        ticket.closed_at = now;
    }
    tickets[idx] = ticket;
    writeTickets(tickets);
    return ticket;
}

export function getTicketCounts() {
    const all = readTickets();
    const byStatus = {};
    const byClass = {};
    const bySource = {};
    let overdueCount = 0;
    const now = new Date();
    for (const t of all) {
        byStatus[t.status] = (byStatus[t.status] || 0) + 1;
        byClass[t.class_] = (byClass[t.class_] || 0) + 1;
        bySource[t.source] = (bySource[t.source] || 0) + 1;
        if (isTicketOverdue(t, now)) overdueCount += 1;
    }
    return { total: all.length, byStatus, byClass, bySource, overdueCount };
}

export function listOverdueTickets(now = new Date()) {
    return readTickets().filter((t) => isTicketOverdue(t, now));
}

export { TICKET_STATUSES, FIX_ACTION_TYPES, SLA_HOURS };
