import { publicMessage } from '../../../lib/publicErrors';
import { withApiErrors, internalError, publicResponse } from '../../../lib/apiErrors';
import path from 'path';

import { canCreateHitlSession, getUserFromRequest } from '../../../lib/auth';
import { attachWorkflowRuntime, getHitlSessionById } from '../../../lib/hitlSessionStore';
import { WorkflowStartBodySchema } from '../../../schemas/ApiSchemas';
import { spawnPythonScript } from '../../../lib/pythonRunner';
import { createLogger } from '../../../lib/logger';

const log = createLogger('api/workflow/start');

function runWorkflowStart(payload) {
    const scriptPath = path.join(process.cwd(), '..', 'backend', 'scripts', 'workflow_start.py');
    const result = spawnPythonScript(scriptPath, payload);

    if (result.error) throw result.error;
    if (result.status !== 0) throw new Error(result.stderr || 'workflow start failed');
    return JSON.parse(result.stdout);
}

async function handler(req, res) {
    const user = getUserFromRequest(req);
    if (!user) {
        return res.status(401).json(publicResponse({ success: false, ...publicMessage('Unauthorized') }));
    }

    if (req.method !== 'POST') {
        return res.status(405).json(publicResponse({ success: false, ...publicMessage('Method not allowed') }));
    }

    if (!canCreateHitlSession(user)) {
        return res.status(403).json(publicResponse({ success: false, ...publicMessage('Forbidden') }));
    }

    try {
        // R2：zod 驗證型別/長度，並確保 metadata 為物件（會 spawn Python runtime）。
        const parsed = WorkflowStartBodySchema.safeParse(req.body);
        if (!parsed.success) {
            return res.status(400).json(publicResponse({ success: false, ...publicMessage('Invalid request body') }));
        }
        const { runId, triggerType = 'manual', sessionId, metadata = {} } = parsed.data;

        if (!runId) {
            return res.status(400).json(publicResponse({ success: false, ...publicMessage('Missing runId') }));
        }

        const runtime = runWorkflowStart({
            runId,
            triggerType,
            metadata: {
                ...metadata,
                startedBy: {
                    id: user.id,
                    username: user.username,
                    displayName: user.displayName,
                    role: user.role,
                },
            },
        });

        let session = null;
        if (sessionId) {
            const existingSession = getHitlSessionById(sessionId);
            if (!existingSession) {
                return res.status(404).json(publicResponse({ success: false, ...publicMessage('Session not found') }));
            }
            session = attachWorkflowRuntime({
                id: sessionId,
                workflowRuntime: runtime,
            });
        }

        return res.status(200).json(publicResponse({
            success: true,
            runtime,
            session,
        }));
    } catch (error) {
        log.error('Workflow start error', error);
        return res.status(500).json(publicResponse({ success: false, ...internalError(error) }));
    }
}

export default withApiErrors(handler);
