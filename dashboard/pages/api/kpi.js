import { publicMessage } from '../../lib/publicErrors';
import { withApiErrors, internalError, publicResponse } from '../../lib/apiErrors';
import { getUserFromRequest } from '../../lib/auth';
import { loadKpiSnapshot } from '../../lib/kpiAggregator';
import { createLogger } from '../../lib/logger';

const log = createLogger('api/kpi');

async function handler(req, res) {
    const user = getUserFromRequest(req);
    if (!user) {
        return res.status(401).json(publicResponse({ success: false, ...publicMessage('Unauthorized') }));
    }

    if (req.method !== 'GET') {
        return res.status(405).json(publicResponse({ success: false, ...publicMessage('Method not allowed') }));
    }

    try {
        const snapshot = loadKpiSnapshot();
        return res.status(200).json(publicResponse({ success: true, ...snapshot }));
    } catch (error) {
        log.error('Load KPI snapshot error', error);
        return res.status(500).json(publicResponse({ success: false, ...internalError(error) }));
    }
}

export default withApiErrors(handler);
