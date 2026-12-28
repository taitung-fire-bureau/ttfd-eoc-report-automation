import { publicMessage } from '../../lib/publicErrors';
import { withApiErrors, internalError, backendError, publicResponse } from '../../lib/apiErrors';
import { canCreateHitlSession, getUserFromRequest } from '../../lib/auth';
import { runBoardQuery } from '../../lib/boardQueryRunner';

export const config = { api: { bodyParser: { sizeLimit: '6mb' } } };

async function handler(req, res) {
  res.setHeader('Cache-Control', 'no-store');
  if (req.method !== 'POST') return res.status(405).json(publicResponse({ ok: false, ...publicMessage('Method not allowed') }));
  const user = getUserFromRequest(req);
  if (!user) return res.status(401).json(publicResponse({ ok: false, ...publicMessage('請先登入。') }));
  if (!canCreateHitlSession(user)) return res.status(403).json(publicResponse({ ok: false, ...publicMessage('沒有匯入資料的權限。') }));
  const { operation, fileName, fileBase64, targetEvent, metadata, reviewConfirmed } = req.body || {};
  if (!['list', 'preview', 'save'].includes(operation)) return res.status(400).json(publicResponse({ ok: false, ...publicMessage('不支援的操作。') }));
  if (operation !== 'preview' && (typeof targetEvent !== 'string' || !targetEvent.trim() || targetEvent.length > 160)) {
    return res.status(400).json(publicResponse({ ok: false, ...publicMessage('請先選擇本系統事件。') }));
  }
  if (operation !== 'list' && (typeof fileName !== 'string' || fileName.length > 180 ||
      !/\.(xlsx|xls|ods)$/i.test(fileName) || /[\\/]/.test(fileName) ||
      typeof fileBase64 !== 'string' || !fileBase64 || fileBase64.length > 5592408)) {
    return res.status(400).json(publicResponse({ ok: false, ...publicMessage('請選擇不超過 4 MB 的 Excel 或 ODS 檔案。') }));
  }
  if (operation === 'save' && (!metadata || typeof metadata !== 'object' || reviewConfirmed !== true)) {
    return res.status(400).json(publicResponse({ ok: false, ...publicMessage('請補齊來源資料並確認同事件、已審核版本。') }));
  }
  try {
    const result = await runBoardQuery({ action: 'a3a_import', operation, fileName, fileBase64,
      targetEvent, metadata, reviewConfirmed, actor: { id: user.id || user.username || '', role: user.role } }, 30000);
    if (result.timedOut) return res.status(504).json(publicResponse({ ok: false, ...publicMessage('檔案處理逾時，請確認檔案大小與格式。') }));
    if (result.error) throw result.error;
    if (result.status !== 0) throw new Error(result.stderr || 'A3a runner failed');
    const payload = JSON.parse(result.stdout || '{}');
    if (!payload.ok) return res.status(payload.errorType === 'business' ? 400 : 500).json(publicResponse({ ok: false, ...backendError(payload) }));
    return res.status(200).json(publicResponse(payload));
  } catch (error) {
    return res.status(500).json(publicResponse({ ok: false, ...internalError(error) }));
  }
}

export default withApiErrors(handler);
