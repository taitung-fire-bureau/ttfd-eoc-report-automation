import { publicMessage, UserFacingError } from '../../../lib/publicErrors';
import { withApiErrors, internalError, publicResponse } from '../../../lib/apiErrors';
import path from 'path';
import { getUserFromRequest, canCreateHitlSession, canViewHitlSessionDetail } from '../../../lib/auth';
import { getHitlSessionById, appendRevisionValidation, linkRevisionSession,
  createHitlSession, attachWorkflowRuntime } from '../../../lib/hitlSessionStore';
import { spawnPythonScriptAsync, spawnPythonScript } from '../../../lib/pythonRunner';
import { reportText } from '../../../lib/reviewHistory';

const running = new Set();
const script = name => path.join(process.cwd(), '..', 'backend', 'scripts', name);

async function handler(req, res) {
  res.setHeader('Cache-Control', 'no-store');
  const user = getUserFromRequest(req);
  if (!user) return res.status(401).json(publicResponse({ success: false, ...publicMessage('請先登入。') }));
  if (req.method !== 'POST') return res.status(405).json(publicResponse({ success: false, ...publicMessage('Method not allowed') }));
  const { sessionId, revisionId } = req.body || {};
  if (typeof sessionId !== 'string' || typeof revisionId !== 'string') return res.status(400).json(publicResponse({ success: false, ...publicMessage('請指定已保存的修訂版本。') }));
  const parent = getHitlSessionById(sessionId);
  if (!parent) return res.status(404).json(publicResponse({ success: false, ...publicMessage('找不到卷宗。') }));
  if (!canCreateHitlSession(user) || !canViewHitlSessionDetail(user, parent)) return res.status(403).json(publicResponse({ success: false, ...publicMessage('沒有修訂檢核權限。') }));
  const revision = parent.textRevisions?.at(-1);
  if (!revision || revision.id !== revisionId || parent.review?.decision === 'approved') return res.status(409).json(publicResponse({ success: false, ...publicMessage('只可檢核尚未核准卷宗的最新修訂，請重新整理。') }));
  if (running.has(sessionId)) return res.status(409).json(publicResponse({ success: false, ...publicMessage('本報正在重新檢核，請稍候。') }));
  running.add(sessionId);
  try {
    let result = revision.validations?.findLast(item => item.status === 'ready_for_review');
    if (!result) {
      const output = await spawnPythonScriptAsync(script('revalidate_text_revision.py'), {
        runId: parent.runId, revision, original: reportText(parent.draftReport), actor: user.username || user.id,
        previousChapterReview: parent.scorecard?.chapter_review || null,
      }, { timeoutMs: 600000 });
      if (output.error || output.status !== 0 || output.timedOut) throw new Error('重新檢核未完成，請稍後重試；目前不會核准此版本。');
      const parsed = JSON.parse(output.stdout);
      if (parsed.success !== true) throw new Error(parsed.error || '重新檢核失敗。');
      result = parsed.result;
      if (!result?.id || result.contentHash !== revision.contentHash) throw new Error('檢核結果與修訂版本不符。');
      appendRevisionValidation(sessionId, revisionId, result);
    }
    // A user may save a new proposal or approve the parent while Python is running.
    const current = getHitlSessionById(sessionId);
    if (current?.textRevisions?.at(-1)?.id !== revisionId || current.review?.decision === 'approved') {
      return res.status(409).json(publicResponse({ success: false, ...publicMessage('檢核期間版本或核准狀態已變更，結果已留存，請重新整理。') }));
    }
    let child = result.sessionId ? getHitlSessionById(result.sessionId) : null;
    if (result.status === 'ready_for_review') {
      if (!child) {
        child = createHitlSession({ createdBy: user, runId: result.runId, source: parent.source,
          draftReport: result.draftReport, scorecard: result.scorecard,
          logicCheck: { requiresHumanReview: true, numericValidation: result.numericValidation,
            sourceConflicts: result.sourceConflicts || [],
            publicationAllowed: true, freshnessWarnings: result.freshnessWarnings },
          metadata: { parentSessionId: parent.id, parentRunId: parent.runId, revisionId,
            revisionVersion: revision.version, revisionContentHash: revision.contentHash,
            reportSeq: result.numericValidation.reportSeq, semanticReview: result.semantic,
            numericValidation: result.numericValidation, publicationAllowed: true },
        });
        linkRevisionSession(sessionId, revisionId, result.id, child.id);
      }
      if (!child.workflowRuntime?.threadId) {
        const output = spawnPythonScript(script('workflow_start.py'), { sessionId: child.id,
          runId: child.runId, triggerType: 'human_review', metadata: { ...child.metadata,
            source: child.source, draftReport: child.draftReport, scorecard: child.scorecard,
            sourceConflicts: child.logicCheck.sourceConflicts,
            startedBy: { id: user.id, username: user.username, displayName: user.displayName, role: user.role } } });
        if (output.error || output.status !== 0) throw new Error('檢核已保存，審核流程尚未啟動；請再次按重新檢核以重試。');
        const runtime = JSON.parse(output.stdout);
        if (!runtime.threadId) throw new Error('審核流程未回傳編號，請重試。');
        child = attachWorkflowRuntime({ id: child.id, workflowRuntime: runtime });
      }
    }
    return res.status(200).json(publicResponse({ success: true, result, session: child,
      revision: getHitlSessionById(sessionId).textRevisions.find(item => item.id === revisionId) }));
  } catch (error) {
    return res.status(error instanceof UserFacingError ? 400 : 500).json(publicResponse({ success: false, ...internalError(error) }));
  } finally { running.delete(sessionId); }
}

export default withApiErrors(handler);
