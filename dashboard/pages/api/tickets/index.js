import { publicMessage } from '../../../lib/publicErrors';
import { withApiErrors, publicResponse } from '../../../lib/apiErrors';
/**
 * GET /api/tickets — list tickets（admin / reviewer only）
 *
 * Query params:
 *   - status: open/in_progress/fixed/verified/closed
 *   - source: hard_gate/a6_reject/a6_modify/agent_b_redo/manual
 *   - runId: filter by run_id
 *   - classCode: A/B/C/D
 *   - includeCounts: '1' → 同時回傳 counts 摘要
 *
 * 回傳：{ success: true, tickets: [...], counts?: {...} }
 */
import { getUserFromRequest, hasRole } from '../../../lib/auth';
import { listTickets, getTicketCounts, SLA_HOURS } from '../../../lib/ticketStore';
import { TicketsQuerySchema } from '../../../schemas/ApiSchemas';
import { createLogger } from '../../../lib/logger';

const log = createLogger('api/tickets');

function handler(req, res) {
    const user = getUserFromRequest(req);
    if (!user) {
        return res.status(401).json(publicResponse({ success: false, ...publicMessage('Unauthorized') }));
    }
    if (!hasRole(user, ['admin', 'reviewer'])) {
        return res.status(403).json(publicResponse({ success: false, ...publicMessage('Forbidden') }));
    }

    if (req.method !== 'GET') {
        res.setHeader('Allow', 'GET');
        return res.status(405).json(publicResponse({ success: false, ...publicMessage('Method not allowed') }));
    }

    try {
        const parsedQuery = TicketsQuerySchema.safeParse(req.query);
        if (!parsedQuery.success) {
            return res.status(400).json(publicResponse({ success: false, ...publicMessage('Invalid query parameters') }));
        }
        const { status, source, runId, classCode, includeCounts } = parsedQuery.data;
        const tickets = listTickets({ status, source, runId, classCode });
        const body = {
            success: true,
            tickets,
            // audit §3.4：把 server 端 SLA_HOURS（從 shared_constants.json）附給 client
            slaHours: SLA_HOURS,
        };
        if (includeCounts === '1' || includeCounts === 'true') {
            body.counts = getTicketCounts();
        }
        return res.status(200).json(publicResponse(body));
    } catch (err) {
        log.error('list failed', err);
        return res.status(500).json(publicResponse({ success: false, ...publicMessage('Internal error') }));
    }
}

export default withApiErrors(handler);
