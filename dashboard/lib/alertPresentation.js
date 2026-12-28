export const FRESHNESS_GUIDANCE = '災情時效警示可繼續產稿；核准前須查證現況並填寫確認說明。數值檢核未通過時仍禁止發布。';

export function freshnessMessage(message = '') {
  return message.replace(/\s*可繼續產稿；核准前須查證現況並填寫確認說明。\s*$/, '');
}

export function alertPresentation(alert, result) {
  const code = alert.code || alert.rule_id || '';
  let card = 'A3';
  let label = '異常稽核';
  let message = alert.description || alert.message || '請確認資料。';
  if (code === 'FMT-STALE-DISASTER') message = freshnessMessage(message);
  if (code.startsWith('FMT-')) { card = 'Format Gate'; label = '格式驗證'; }
  if (code === 'E016' || /^NV-[SIP]/.test(code)) { card = '數值來源檢核'; label = '數值來源與公式'; }
  if (/^NV-[BX]/.test(code) || ['E009', 'E010'].includes(code)) { card = '跨報檢核'; label = '上一報一致性'; }
  if (code === 'E015') { card = 'Agent B'; label = '品質評分'; }
  if (['E016', 'NV-S001'].includes(code)) {
    const n = result?.numericValidation?.summary?.unverified ?? result?.valueProvenance?.unsourced_count;
    if (n != null) message = `報告中有 ${n} 個數字尚未驗證來源，包含可能的缺資料占位值。請檢查來源資料與欄位對應後重新產報；目前不能核准發布。`;
  }
  if (code === 'NV-B001') message = `找不到第 ${result?.numericValidation?.baseline?.requiredReportSeq ?? '上一'} 報的合格核准版本，因此本報未做跨報比對；不會單因這項警示阻擋發布。`;
  return { code, card, label, message, href: `#stage-${encodeURIComponent(card)}` };
}

// 合併跨檢核器的同義摘要，但保留每一條原始明細及不同來源位置。
export function groupedAlerts(result) {
  const groups = new Map();
  const alerts = [...(result?.humanConfirmationReasons || []), ...(result?.numericValidation?.alerts || [])];
  const scorecard = result?.scorecard;
  if (scorecard?.verdict === 'FAIL' && scorecard.ai_quality_status !== 'AI_QUALITY_UNAVAILABLE') {
    const reasons = (scorecard.failed_reasons || []).filter(reason => typeof reason === 'string' && reason.trim());
    const score = scorecard.overall_weighted_score;
    const threshold = scorecard.passing_threshold;
    if (typeof score === 'number' && typeof threshold === 'number' && score < threshold) {
      reasons.unshift(`總分 ${score} 未達通過門檻 ${threshold}。`);
    }
    if (!reasons.length) {
      const names = { faithfulness: '忠實度', context_recall: '資料涵蓋率', answer_relevancy: '內容相關性', coherence: '連貫性' };
      for (const [dimension, failure] of Object.entries(scorecard.per_dim_failures || {})) {
        reasons.push(`${names[dimension] || dimension}未達單項門檻：${failure.score} < ${failure.threshold}。`);
      }
    }
    if (!reasons.length) reasons.push('品質評分未通過，但本次評分結果未提供具體失敗原因，請查看評分紀錄。');
    for (const reason of new Set(reasons)) {
      alerts.push({ code: 'E015', description: reason });
    }
  }
  for (const alert of alerts) {
    const info = alertPresentation(alert, result);
    if (!groups.has(info.card)) groups.set(info.card, { ...info, items: [] });
    const group = groups.get(info.card);
    const key = JSON.stringify([info.message, alert.canonical_key, alert.report_location, alert.source_location]);
    let item = group.items.find(item => item.key === key);
    if (!item) { item = { key, message: info.message, originals: [] }; group.items.push(item); }
    if (!item.originals.some(raw => JSON.stringify(raw) === JSON.stringify(alert))) item.originals.push(alert);
  }
  return [...groups.values()];
}
