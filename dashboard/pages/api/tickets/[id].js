import { publicMessage, UserFacingError } from '../../../lib/publicErrors';
import { withApiErrors, internalError, publicResponse } from '../../../lib/apiErrors';
/**
 * GET /api/tickets/:id — single ticket detail（admin / reviewer only）
 * PATCH /api/tickets/:id — append a fix action（admin / reviewer only）
 *
 * PATCH body:
 *   { action_type, actor?, description?, evidence_before?, evidence_after? }
 *
 * 回傳：{ success: true, ticket: {...} }
 */
import { getUserFromRequest, hasRole } from '../../../lib/auth';
import { appendFixAction, getTicketById } from '../../../lib/ticketStore';
import { TicketPatchBodySchema } from '../../../schemas/ApiSchemas';

function handler(req, res) {
    const user = getUserFromRequest(req);
    if (!user) {
        return res.status(401).json(publicResponse({ success: false, ...publicMessage('Unauthorized') }));
    }
    if (!hasRole(user, ['admin', 'reviewer'])) {
        return res.status(403).json(publicResponse({ success: false, ...publicMessage('Forbidden') }));
    }

    const { id } = req.query;
    if (!id) {
        return res.status(400).json(publicResponse({ success: false, ...publicMessage('Missing id') }));
    }

    if (req.method === 'GET') {
        const ticket = getTicketById(id);
        if (!ticket) {
            return res.status(404).json(publicResponse({ success: false, ...publicMessage('Ticket not found') }));
        }
        return res.status(200).json(publicResponse({ success: true, ticket }));
    }

    if (req.method === 'PATCH') {
        const parsed = TicketPatchBodySchema.safeParse(req.body || {});
        if (!parsed.success) {
            return res.status(400).json(publicResponse({ success: false, ...publicMessage('Invalid request body') }));
        }
        const { action_type, actor, description, evidence_before, evidence_after } = parsed.data;
        if (!action_type) {
            return res.status(400).json(publicResponse({ success: false, ...publicMessage('action_type required') }));
        }
        try {
            const updated = appendFixAction(id, {
                action_type,
                actor: actor || user.username,
                description: description || '',
                evidence_before,
                evidence_after,
            });
            if (!updated) {
                return res.status(404).json(publicResponse({ success: false, ...publicMessage('Ticket not found') }));
            }
            return res.status(200).json(publicResponse({ success: true, ticket: updated }));
        } catch (err) {
            return res.status(err instanceof UserFacingError ? 400 : 500).json(publicResponse({ success: false, ...internalError(err) }));
        }
    }

    res.setHeader('Allow', 'GET, PATCH');
    return res.status(405).json(publicResponse({ success: false, ...publicMessage('Method not allowed') }));
}

export default withApiErrors(handler);
