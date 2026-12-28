import { publicMessage } from '../../../lib/publicErrors';
import { withApiErrors, publicResponse } from '../../../lib/apiErrors';
import path from 'path';
import { getUserFromRequest, canViewHitlSessionDetail } from '../../../lib/auth';
import { getHitlSessionById } from '../../../lib/hitlSessionStore';
import { spawnPythonScriptAsync } from '../../../lib/pythonRunner';
import { reportText } from '../../../lib/reviewHistory';
import { sourceCandidateKey } from '../../../lib/sourceCandidateKey';
import { revisionHash } from '../../../lib/textRevision';

async function handler(req, res) {
  res.setHeader('Cache-Control', 'no-store');
  if (req.method !== 'GET') return res.status(405).json(publicResponse({ success: false, ...publicMessage('Method not allowed') }));
  const user = getUserFromRequest(req);
  if (!user) return res.status(401).json(publicResponse({ success: false, ...publicMessage('請先登入。') }));
  const id = req.query?.sessionId;
  if (typeof id !== 'string' || !id || id.length > 200) return res.status(400).json(publicResponse({ success: false, ...publicMessage('請指定審核卷宗。') }));
  const session = getHitlSessionById(id);
  if (!session) return res.status(404).json(publicResponse({ success: false, ...publicMessage('找不到審核卷宗。') }));
  if (!canViewHitlSessionDetail(user, session)) return res.status(403).json(publicResponse({ success: false, ...publicMessage('沒有查看此卷宗的權限。') }));
  try {
    const output = await spawnPythonScriptAsync(path.join(process.cwd(), '..', 'backend', 'scripts', 'review_source_candidates.py'),
      { runId: session.runId, body: reportText(session.draftReport) }, { timeoutMs: 20000 });
    if (output.error || output.status !== 0 || output.timedOut) throw new Error();
    const result = JSON.parse(output.stdout);
    if (!result.success) return res.status(409).json(publicResponse(result));
    if (result.runId !== session.runId || !Array.isArray(result.findings)) throw new Error();
    const records = getHitlSessionById(id)?.sourceConfirmations || [];
    const hash = revisionHash(reportText(session.draftReport));
    const findings = result.findings.map(item => ({ ...item, confirmation: records.find(record => record.candidateKey === sourceCandidateKey(item) && record.draftHash === hash) || null }));
    return res.status(200).json(publicResponse({ ...result, findings, sessionId: id }));
  } catch {
    return res.status(503).json(publicResponse({ success: false, ...publicMessage('來源提示讀取未完成，請按重新整理重試；不代表沒有疑點。') }));
  }
}

export default withApiErrors(handler);
