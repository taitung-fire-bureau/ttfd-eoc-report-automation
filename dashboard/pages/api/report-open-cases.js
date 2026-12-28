import { publicMessage } from '../../lib/publicErrors';
import { withApiErrors, backendError, publicResponse } from '../../lib/apiErrors';
import { canCreateHitlSession, getUserFromRequest } from '../../lib/auth';
import { runBoardQuery } from '../../lib/boardQueryRunner';

async function handler(req, res) {
  if (req.method !== 'POST') return res.status(405).json(publicResponse({ ok: false, ...publicMessage('Method not allowed') }));
  const user = getUserFromRequest(req);
  if (!user) return res.status(401).json(publicResponse({ ok: false, ...publicMessage('請先登入。') }));
  if (!canCreateHitlSession(user)) return res.status(403).json(publicResponse({ ok: false, ...publicMessage('沒有下載草稿資料的權限。') }));
  const { snapshotId } = req.body || {};
  if (typeof snapshotId !== 'string' || !/^LAYOUT-[a-f0-9]{32}$/.test(snapshotId)) {
    return res.status(400).json(publicResponse({ ok: false, ...publicMessage('請先快速產報，再下載未結案件總表。') }));
  }
  try {
    const result = await runBoardQuery({ action: 'export_open_cases', snapshotId }, 30000);
    if (result.timedOut) return res.status(504).json(publicResponse({ ok: false, ...publicMessage('總表產生逾時，請重試。') }));
    if (result.error || result.status !== 0) throw new Error('總表產生失敗。');
    const payload = JSON.parse(result.stdout || '{}');
    if (!payload.ok || !payload.file_base64) return res.status(409).json(publicResponse({ ok: false, ...backendError(payload) }));
    res.setHeader('Cache-Control', 'private, no-store');
    res.setHeader('Content-Type', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet');
    res.setHeader('Content-Disposition', `attachment; filename="EMIC_open_cases.xlsx"; filename*=UTF-8''${encodeURIComponent(payload.file_name)}`);
    return res.status(200).send(Buffer.from(payload.file_base64, 'base64'));
  } catch {
    return res.status(500).json(publicResponse({ ok: false, ...publicMessage('未結案件總表產生失敗，請重試。') }));
  }
}

export default withApiErrors(handler);
