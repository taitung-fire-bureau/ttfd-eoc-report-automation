export function reportText(report) {
  if (typeof report === 'string') return report;
  return report?.body || report?.content || report?.markdown || '';
}

// Older sessions only retained the last review; do not manufacture a full history.
export function reviewHistory(session) {
  if (Array.isArray(session?.reviewHistory) && session.reviewHistory.length) return session.reviewHistory;
  return session?.review ? [{ ...session.review, legacy: true }] : [];
}

export const reviewDecisionLabel = decision => ({
  approved: '核准', changes_requested: '標記需修正', rejected: '退回／不採用', modified: '人工修改',
}[decision] || decision || '尚未決策');
