import { spawn } from 'child_process';
import path from 'path';
import { getUserFromRequest } from '../../lib/auth';
import { RunPipelineBodySchema } from '../../schemas/ApiSchemas';
import { createLogger } from '../../lib/logger';
import { describeFailure, isFailedRun, recordFailedRun } from '../../lib/failedRunSession';
import { resolvePythonCommand } from '../../lib/pythonCommand';
import { internalError, publicResponse, withApiErrors } from '../../lib/apiErrors';
import { publicError, publicMessage } from '../../lib/publicErrors';

const log = createLogger('api/run-pipeline');

async function handler(req, res) {
    if (req.method !== 'POST') return res.status(405).json(publicResponse({ ok: false, ...publicMessage('Method not allowed') }));
    const user = getUserFromRequest(req);
    if (!user) return res.status(401).json(publicResponse({ ok: false, ...publicMessage('未授權') }));
    const parsed = RunPipelineBodySchema.safeParse(req.body);
    if (!parsed.success || !parsed.data.data) return res.status(400).json(publicResponse({ ok: false, ...publicMessage('Invalid request body') }));

    let pipelineResult = null;
    let streamError = null;
    let recordedFailure = false;
    let streaming = false;
    const emit = (event) => {
        if (!res.writableEnded) res.write(JSON.stringify(publicResponse(event)) + '\n');
    };
    const recordFailure = (exitCode) => {
        if (recordedFailure) return;
        recordedFailure = true;
        const failureReason = describeFailure({ result: pipelineResult, exitCode, streamError });
        const recorded = recordFailedRun({
            user, runId: pipelineResult?.runId,
            source: parsed.data.source || 'dashboard', failureReason,
            metadata: {
                source: parsed.data.source, stoppedAt: pipelineResult?.stoppedAt || null,
                eventName: parsed.data.eventName || null, reportSeq: parsed.data.reportSeq ?? null,
                exitCode,
            },
        });
        if (recorded?.session && streaming) {
            emit({ event: 'review_session', sessionId: recorded.session.id,
                runId: recorded.session.runId, reviewType: 'failed_run', failureReason,
                workflowRuntime: recorded.workflowRuntime || null });
        }
    };

    let pythonCommand;
    try {
        pythonCommand = resolvePythonCommand();
    } catch (error) {
        recordFailure(1);
        return res.status(500).json(publicResponse({ ok: false, ...internalError(error) }));
    }
    res.setHeader('Content-Type', 'application/x-ndjson; charset=utf-8');
    res.setHeader('Cache-Control', 'no-cache, no-transform');
    res.setHeader('X-Accel-Buffering', 'no');
    if (typeof res.flushHeaders === 'function') res.flushHeaders();
    streaming = true;

    const scriptPath = path.join(process.cwd(), '..', 'backend', 'scripts', 'run_pipeline.py');
    let child;
    try {
        child = spawn(pythonCommand, [scriptPath], { env: process.env, windowsHide: true });
    } catch (error) {
        log.error('Spawn pipeline failed', error);
        emit({ event: 'error', ...publicError('PIPELINE_START_FAILED') });
        recordFailure(1);
        return res.end();
    }

    let buf = '';
    let stderrTail = '';
    const forwardLine = (line) => {
        if (!line.trim()) return;
        let event;
        try { event = JSON.parse(line); } catch {
            log.error('Invalid pipeline NDJSON', { line });
            streamError = 'PIPELINE_FAILED';
            emit({ event: 'error', ...publicError('PIPELINE_FAILED') });
            return;
        }
        if (event?.event === 'error') {
            log.error('Pipeline reported error', event);
            streamError = 'PIPELINE_FAILED';
            emit({ event: 'error', ...publicError('PIPELINE_FAILED') });
        } else if (event?.event === 'result') {
            pipelineResult = event.result;
            emit({ event: 'result', result: pipelineResult });
        } else if (event?.event === 'stage') {
            emit(event);
        }
    };
    child.stdout.setEncoding('utf-8');
    child.stdout.on('data', (chunk) => {
        buf += chunk;
        let index;
        while ((index = buf.indexOf('\n')) >= 0) {
            forwardLine(buf.slice(0, index));
            buf = buf.slice(index + 1);
        }
    });
    child.stderr.setEncoding('utf-8');
    child.stderr.on('data', (chunk) => {
        log.error('Pipeline stderr', { stderr: chunk });
        stderrTail = (stderrTail + chunk).slice(-500);
    });
    child.on('error', (error) => {
        log.error('Pipeline process error', error);
        streamError = 'PIPELINE_START_FAILED';
        emit({ event: 'error', ...publicError('PIPELINE_START_FAILED') });
    });
    child.on('close', (code) => {
        forwardLine(buf);
        if (code !== 0) {
            log.error('Pipeline failed', { exitCode: code, stderrTail });
            emit({ event: 'error', ...publicError('PIPELINE_FAILED') });
        }
        // 瀏覽器即使離線，仍由伺服器建立失敗卷宗與工作流關聯。
        if (isFailedRun({ result: pipelineResult, exitCode: code })) recordFailure(code);
        if (!res.writableEnded) res.end();
    });
    child.stdin.on('error', (error) => { log.error('Pipeline input failed', error); });
    child.stdin.write(JSON.stringify(parsed.data));
    child.stdin.end();
    req.on('close', () => {
        if (child && !child.killed) {
            try { child.kill(); } catch (error) { log.warn('Pipeline cleanup failed', error); }
        }
    });
}

export default withApiErrors(handler);
