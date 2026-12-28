import { publicMessage, UserFacingError } from '../../../lib/publicErrors';
import { withApiErrors, internalError, publicResponse } from '../../../lib/apiErrors';
import { getUserFromRequest, canCreateHitlSession, canViewHitlSessionDetail } from '../../../lib/auth';
import { getHitlSessionById, appendSourceConfirmation } from '../../../lib/hitlSessionStore';

function handler(req, res) {
  res.setHeader('Cache-Control', 'no-store');
  const user = getUserFromRequest(req);
  if (!user) return res.status(401).json(publicResponse({ success: false, ...publicMessage('請先登入。') }));
  if (req.method !== 'POST') return res.status(405).json(publicResponse({ success: false, ...publicMessage('Method not allowed') }));
  const id = req.body?.sessionId;
  if (typeof id !== 'string' || !id || id.length > 200) return res.status(400).json(publicResponse({ success: false, ...publicMessage('無效的卷宗編號。') }));
  const session = getHitlSessionById(id);
  if (!session) return res.status(404).json(publicResponse({ success: false, ...publicMessage('找不到卷宗。') }));
  if (!canCreateHitlSession(user) || !canViewHitlSessionDetail(user, session)) return res.status(403).json(publicResponse({ success: false, ...publicMessage('沒有登錄此卷宗查證紀錄的權限。') }));
  try {
    const confirmation = appendSourceConfirmation(id, req.body, user);
    return res.status(201).json(publicResponse({ success: true, confirmation }));
  } catch (error) {
    return res.status(error instanceof UserFacingError ? 400 : 500).json(publicResponse({ success: false, ...internalError(error) }));
  }
}

export default withApiErrors(handler);
