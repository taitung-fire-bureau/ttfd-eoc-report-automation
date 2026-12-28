import { alertPresentation, groupedAlerts } from '../lib/alertPresentation';

test('freshness guidance is removed from each display message while retaining source details', () => {
  const description = '海域；最後通報昨天，已逾 28 小時。可繼續產稿；核准前須查證現況並填寫確認說明。';
  const alert = { code: 'FMT-STALE-DISASTER', description };
  expect(alertPresentation(alert).message).toBe('海域；最後通報昨天，已逾 28 小時。');
  expect(alert.description).toBe(description);
  expect(alertPresentation({ code: 'E016', description }).message).toBe(description);
});

test.each([
  ['FMT-STALE-DISASTER', 'Format Gate'], ['E016', '數值來源檢核'],
  ['NV-S001', '數值來源檢核'], ['NV-B001', '跨報檢核'], ['E009', '跨報檢核'],
])('maps %s to its stage', (code, card) => {
  const info = alertPresentation({ code, description: '原始說明' });
  expect(info.card).toBe(card);
  expect(decodeURIComponent(info.href)).toBe(`#stage-${card}`);
});

test('uses plain wording without claiming all unverified numbers are wrong', () => {
  const info = alertPresentation({ rule_id: 'NV-S001' }, { numericValidation: { summary: { unverified: 525 } } });
  expect(info.message).toContain('525 個數字尚未驗證來源');
  expect(info.message).toContain('占位值');
});

test('groups duplicate summaries across panels and retains original codes', () => {
  const result = {
    humanConfirmationReasons: [{ code: 'E016', description: '來源未驗證' }, { code: 'NV-S001', description: '數字未驗證' }],
    numericValidation: { summary: { unverified: 523 }, alerts: [{ code: 'NV-S001', description: '數字未驗證' }] },
  };
  const groups = groupedAlerts(result);
  expect(groups).toHaveLength(1);
  expect(groups[0].items).toHaveLength(1);
  expect(groups[0].items[0].originals).toHaveLength(2);
});
test('does not merge alerts referring to different source rows', () => {
  const groups = groupedAlerts({ humanConfirmationReasons: [
    { code: 'FMT-STALE-DISASTER', description: '資料過期', source_location: { source_record_id: '23' } },
    { code: 'FMT-STALE-DISASTER', description: '資料過期', source_location: { source_record_id: '24' } },
  ] });
  expect(groups).toHaveLength(1);
  expect(groups[0].items).toHaveLength(2);
  expect(groupedAlerts(null)).toEqual([]);
});

test('FAIL with a passing total still shows the failed dimension and supports stage linking', () => {
  const groups = groupedAlerts({ scorecard: { verdict: 'FAIL', overall_weighted_score: 0.83, passing_threshold: 0.8,
    failed_reasons: ['忠實度未達單項門檻：0.6 < 0.7'] } });
  expect(groups[0].card).toBe('Agent B');
  expect(groups[0].items[0].message).toContain('忠實度');
  expect(groups[0].items).toHaveLength(1);
});
test('total failure reports the actual threshold and missing explanations are explicit', () => {
  expect(groupedAlerts({ scorecard: { verdict: 'FAIL', overall_weighted_score: 0.6, passing_threshold: 0.8 } })[0].items[0].message).toContain('0.6 未達通過門檻 0.8');
  expect(groupedAlerts({ scorecard: { verdict: 'FAIL' } })[0].items[0].message).toContain('未提供具體失敗原因');
  expect(groupedAlerts({ scorecard: { verdict: 'NOT_ASSESSED', ai_quality_status: 'AI_QUALITY_UNAVAILABLE' } })).toEqual([]);
  expect(groupedAlerts({ scorecard: { verdict: 'PASS' } })).toEqual([]);
});
