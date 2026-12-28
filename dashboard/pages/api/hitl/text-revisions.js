import { publicMessage, UserFacingError } from '../../../lib/publicErrors';
import { withApiErrors, internalError, publicResponse } from '../../../lib/apiErrors';
import { getUserFromRequest, canCreateHitlSession, canViewHitlSessionDetail } from '../../../lib/auth';
import { getHitlSessionById, appendTextRevision } from '../../../lib/hitlSessionStore';
import { revisionHash } from '../../../lib/textRevision';
import { reportText } from '../../../lib/reviewHistory';

function handler(req, res) {
  res.setHeader('Cache-Control', 'no-store');
  const user = getUserFromRequest(req);
  if (!user) return res.status(401).json(publicResponse({ success: false, ...publicMessage('請先登入。') }));
  if (!['GET', 'POST'].includes(req.method)) return res.status(405).json(publicResponse({ success: false, ...publicMessage('Method not allowed') }));
  const id = req.method === 'GET' ? req.query.id : req.body?.sessionId;
  if (typeof id !== 'string' || id.length > 200) return res.status(400).json(publicResponse({ success: false, ...publicMessage('無效的卷宗編號。') }));
  const session = getHitlSessionById(id);
  if (!session) return res.status(404).json(publicResponse({ success: false, ...publicMessage('找不到卷宗。') }));
  if (!canViewHitlSessionDetail(user, session)) return res.status(403).json(publicResponse({ success: false, ...publicMessage('沒有存取此卷宗的權限。') }));
  if (req.method === 'GET') {
    const revisions = session.textRevisions || [];
    const parent = session.metadata?.parentSessionId ? getHitlSessionById(session.metadata.parentSessionId) : null;
    const originRevision = parent && canViewHitlSessionDetail(user, parent)
      ? (parent.textRevisions || []).find(item => item.id === session.metadata.revisionId) || null : null;
    const content = revisions.at(-1)?.content ?? reportText(session.draftReport);
    return res.status(200).json(publicResponse({ success: true, revisions, originRevision, content, baseHash: revisionHash(content),
      canEdit: canCreateHitlSession(user) && !!content && session.review?.decision !== 'approved' }));
  }
  if (!canCreateHitlSession(user)) return res.status(403).json(publicResponse({ success: false, ...publicMessage('沒有修訂權限。') }));
  try {
    const revision = appendTextRevision(id, req.body, user);
    return res.status(201).json(publicResponse({ success: true, revision }));
  } catch (error) {
    return res.status(error instanceof UserFacingError ? 400 : 500).json(publicResponse({ success: false, ...internalError(error) }));
  }
}

export default withApiErrors(handler);
