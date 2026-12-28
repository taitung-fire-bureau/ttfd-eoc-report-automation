import { UserFacingError } from './publicErrors';
import { randomUUID } from 'crypto';
import { revisionHash } from './textRevision';
import { reportText } from './reviewHistory';

function requiredText(value, name, max) {
  if (typeof value !== 'string' || !value.trim() || value.length > max) throw new UserFacingError(`請填寫${name}（上限 ${max} 字元）。`);
  return value.trim();
}

export function createSourceConfirmation(session, input, user) {
  const department = requiredText(input.department, '確認局處', 100);
  const contact = requiredText(input.contact, '聯繫對象', 100);
  const result = requiredText(input.result, '確認結果／更正原因', 4000);
  const evidenceIds = input.evidenceIds;
  if (!Array.isArray(evidenceIds) || evidenceIds.length > 100 || evidenceIds.some(id => typeof id !== 'string')) throw new UserFacingError('請選擇有效的來源證據。');
  const sources = Array.isArray(session.draftReport?.sources) ? session.draftReport.sources : [];
  const available = new Set(sources.map(source => source.evidence_id).filter(Boolean));
  if (evidenceIds.some(id => !available.has(id))) throw new UserFacingError('來源證據不屬於本次草稿，請重新整理。');
  if (available.size && !evidenceIds.length) throw new UserFacingError('請至少選擇一筆查證的來源證據。');
  const ids = [...new Set(evidenceIds)];
  return {
    id: randomUUID(), runId: session.runId, sessionId: session.id,
    recordedAt: new Date().toISOString(),
    recordedBy: { id: user.id, username: user.username, displayName: user.displayName, role: user.role },
    department, contact, result, evidenceIds: ids,
    // Capture the saved source, never a source body supplied by the browser.
    sourceSnapshots: sources.filter(source => ids.includes(source.evidence_id)),
    sourceStatus: ids.length ? 'linked' : 'unavailable',
    draftHash: revisionHash(reportText(session.draftReport)),
    type: 'human_source_confirmation',
    candidateKey: typeof input.candidateKey === 'string' && input.candidateKey.length <= 20000 ? input.candidateKey : null,
  };
}
