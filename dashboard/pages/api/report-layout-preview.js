import { publicMessage } from '../../lib/publicErrors';
import { withApiErrors, internalError, backendError, publicResponse } from '../../lib/apiErrors';
import { canCreateHitlSession, getUserFromRequest } from '../../lib/auth';
import { issueArtifactToken } from '../../lib/artifactTokens';
import { runBoardQuery } from '../../lib/boardQueryRunner';

async function handler(req, res) {
  if (req.method !== 'POST') return res.status(405).json(publicResponse({ ok: false, ...publicMessage('Method not allowed') }));
  const user = getUserFromRequest(req);
  if (!user) return res.status(401).json(publicResponse({ ok: false, ...publicMessage('請先登入。') }));
  if (!canCreateHitlSession(user)) return res.status(403).json(publicResponse({ ok: false, ...publicMessage('沒有產生草稿的權限。') }));
  const { event = '', seq = null, a3aImportId } = req.body || {};
  if (typeof event !== 'string' || event.length > 160 ||
      (seq !== null && (!Number.isInteger(seq) || seq < 1 || seq > 9999))) {
    return res.status(400).json(publicResponse({ ok: false, ...publicMessage('事件或報次不正確。') }));
  }
  if (a3aImportId !== undefined && (typeof a3aImportId !== 'string' || !/^A3A-[a-f0-9]{64}$/.test(a3aImportId) || !event.trim())) {
    return res.status(400).json(publicResponse({ ok: false, ...publicMessage('請選擇目前事件的 A3a 匯入版本。') }));
  }
  // Fixed action and draft kind: never accept client-selected commands or publication flags.
  try {
    const result = await runBoardQuery({ action: 'layout_preview', event, seq, ...(a3aImportId ? { a3aImportId } : {}) }, 90000);
    if (result.timedOut) return res.status(504).json(publicResponse({ ok: false, ...publicMessage('快速草稿產生逾時，請稍後再試。') }));
    if (result.error) throw result.error;
    if (result.status !== 0) throw new Error(result.stderr || 'Layout preview failed');
    const payload = JSON.parse(result.stdout || '{}');
    if (payload.ok !== true || !payload.docx_path) return res.status(payload.errorType === 'business' ? 400 : 500).json(publicResponse({ ok: false, ...backendError(payload) }));
    return res.status(200).json(publicResponse({
      ok: true, md: payload.md, snapshotId: payload.snapshot_id, sources: payload.sources,
      event: payload.event, seq: payload.seq, statisticsCutoff: payload.statistics_cutoff,
      sourceUsed: payload.source_used, fallbackReason: payload.fallback_reason,
      boardAvailable: payload.board_available, riverSelection: payload.river_selection,
      dispatchImport: payload.dispatch_import,
      caseSelection: payload.case_selection,
      refreshStatus: payload.refresh_status || [],
      warnings: payload.warnings || [], isDraft: true, comparisonStatus: 'not_run', publicationAllowed: false,
      downloadToken: issueArtifactToken({ filePath: payload.docx_path, kind: 'draft', sha256: payload.artifact_sha256 }),
    }));
  } catch (error) {
    return res.status(500).json(publicResponse({ ok: false, ...internalError(error) }));
  }
}

export default withApiErrors(handler);
