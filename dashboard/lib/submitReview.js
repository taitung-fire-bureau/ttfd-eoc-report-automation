// A replacement is acknowledged against the exact current approved run, not a boolean.
export async function submitReview(payload, fetcher = fetch, confirmReplacement = message => window.confirm(message)) {
  const send = body => fetcher('/api/hitl/review', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  }).then(response => response.json());
  let result = await send(payload);
  if (payload.decision === 'approved' && result.reasonCode === 'REPORT_REPLACEMENT_CONFIRMATION' && result.replacement?.runId) {
    const old = result.replacement;
    const message = `第 ${old.reportSeq} 報已有核准版本（${old.approvedAt || '時間未提供'}）。\n\n這次核准會將新版設為目前版本，後續產報將使用新版作為上一報基準。舊版與已產生報告的基準紀錄仍保留，不會自動重算。\n\n確定取代目前第 ${old.reportSeq} 報嗎？`;
    if (!confirmReplacement(message)) return { cancelled: true };
    result = await send({ ...payload, replacementRunId: old.runId });
  }
  return result;
}
