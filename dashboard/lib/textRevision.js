import { UserFacingError } from './publicErrors';
import { createHash, randomUUID } from 'crypto';
import { reportText } from './reviewHistory';

export const revisionHash = content => createHash('sha256').update(content, 'utf8').digest('hex');

export function createTextRevision(session, input, user) {
  const original = reportText(session.draftReport);
  const previous = session.textRevisions?.at(-1);
  const before = previous?.content ?? original;
  if (!original) throw new UserFacingError('此卷宗沒有草稿，無法建立文字修訂。');
  if (session.review?.decision === 'approved') throw new UserFacingError('此卷宗已送出核准，請另建報告版本。');
  if (input.baseHash !== revisionHash(before)) throw new UserFacingError('草稿版本已變更，請重新整理後再編輯。');
  if (typeof input.content !== 'string' || !input.content.trim() || input.content.length > 500000) throw new UserFacingError('請提供有效的修訂內容（上限 50 萬字元）。');
  if (typeof input.reason !== 'string' || !input.reason.trim() || input.reason.length > 4000) throw new UserFacingError('請填寫修改理由（上限 4,000 字元）。');
  if (input.content === before) throw new UserFacingError('內容未變更，無需建立修訂。');
  // This is only a preliminary guard, NOT proof of semantic equivalence.
  const numbers = value => JSON.stringify(value.normalize('NFKC').match(/\d+(?:[.,]\d+)*/g) || []);
  if (numbers(original) !== numbers(input.content)) throw new UserFacingError('數字內容有變更，請回來源訂正後重新產報。');
  const sources = Array.isArray(session.draftReport?.sources) ? session.draftReport.sources : [];
  const available = new Set(sources.map(source => source.evidence_id).filter(Boolean));
  const evidenceIds = input.evidenceIds || [];
  if (!Array.isArray(evidenceIds) || evidenceIds.length > 200 || evidenceIds.some(id => typeof id !== 'string' || !available.has(id))) throw new UserFacingError('修訂依據必須來自本份草稿的來源清單。');
  return {
    id: randomUUID(), version: (previous?.version || 0) + 1,
    createdAt: new Date().toISOString(),
    actor: { id: user.id, username: user.username, displayName: user.displayName, role: user.role },
    originalHash: revisionHash(original), baseHash: revisionHash(before), contentHash: revisionHash(input.content),
    before, content: input.content, reason: input.reason.trim(), evidenceIds: [...new Set(evidenceIds)],
    status: 'pending_revalidation',
  };
}
