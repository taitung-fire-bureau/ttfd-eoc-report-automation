// 流程狀態卡片的顯示邏輯（純函式，供 PipelineHomeTemplate 與 Jest 直測；boardSourceBadge 前例）。
// DEVLOG-048/049 行為（回歸測試釘死於 __tests__/pipelineCards.test.js）：
//   - 藍框(running)必伴隨 value「執行中」——只亮框使用者會當作沒在動
//   - 串流過渡：階段已 done/error 但最終 result 未回時，value 補「完成/未通過」而非停在「待執行」
//   - A6：無 runtime session（評分 PASS 路徑）但人工已決策 → 顯示審核結果；有 runtime 且 completed → 綠框
//   - Hard Gate：整輪跑完且無警示 → 「未觸發」綠框（沒觸發是好事），不再誤顯「尚未啟動」

export function runtimeLabel(runtime) {
  if (!runtime) return '尚未啟動';
  const status = runtime.status || runtime.lastResumeResult?.status;
  const labels = {
    pending_human_review: '等待人工確認', running: '執行中',
    completed: '流程已結束', error: '執行失敗', resumed: '已繼續執行',
  };
  return labels[status] ? `${labels[status]}（${status}）` : status || '已啟動';
}

// A6 人工決策 → 卡片文字（reviewStatus.type 由 index.js submitHumanReview 設定）
const REVIEW_DECISION_CARD = {
  approved: { value: '已核准', detail: '人工確認完成，以本次核准版本為準' },
  rejected: { value: '退回／不採用（舊決策）', detail: '人工不採用，流程結束' },
  changes_requested: { value: '需修正', detail: '請回來源訂正後重新產報' },
  modified: { value: '已修改', detail: '以人工修改版為準' },
};

export function stageState(id, ctx) {
  const {
    collectStep,
    data,
    logicCheck,
    schemaErrors,
    hardGateWarnings,
    pipelineResult,
    pipelineStageStatus,
    reviewStatus,
    workflowRuntime,
  } = ctx;

  if (id === 'Format Gate' && pipelineResult?.formatGate?.passed === false) return 'error';
  if (id === 'Format Gate' && pipelineResult?.formatGate?.violations?.some(v => v.requires_confirmation)) return 'warning';
  if ((id === '數值來源檢核' || id === '跨報檢核') && pipelineResult?.numericValidation) return validationCard(id, pipelineResult).state;
  if (id === 'A6' && reviewStatus?.type) return ['rejected', 'changes_requested'].includes(reviewStatus.type) ? 'warning' : 'done';
  // 後端串流名稱與畫面卡片名稱不同；只依實際階段事件亮燈。
  const streamId = id === '跨報檢核' ? '跨報數值檢核' : id;
  const liveState = pipelineStageStatus?.[streamId];
  if (liveState) return liveState;

  if (id === 'A1' && collectStep === 0) return 'running';
  if (id === 'A2' && collectStep === 0) return 'running';
  if (id === 'A3' && collectStep === 4) return 'running';

  if (id === 'A1') {
    if (schemaErrors?.length) return 'error';
    return data ? 'done' : 'idle';
  }
  if (id === 'A2') {
    if (data?.dataStatus?.a2?.status === 'degraded') return 'warning';
    return data ? 'done' : 'idle';
  }
  if (id === 'A3') {
    if (logicCheck?.warnings?.length) return 'warning';
    return logicCheck ? 'done' : 'idle';
  }
  if (id === 'A4') return pipelineResult ? 'done' : 'idle';
  if (id === 'Format Gate') {
    if (!pipelineResult?.formatGate) return 'idle';
    return pipelineResult.formatGate.passed ? 'done' : 'error';
  }
  if (id === 'A5') return pipelineResult?.draftReport ? 'done' : 'idle';
  if (id === 'Agent B') {
    if (!pipelineResult?.scorecard) return 'idle';
    return pipelineResult.scorecard.verdict === 'FAIL' || pipelineResult.humanReviewRequired ? 'warning' : 'done';
  }
  if (id === 'A6') {
    if (workflowRuntime) {
      const status = workflowRuntime.status || workflowRuntime.lastResumeResult?.status;
      if (status === 'completed') return 'done';
      if (status === 'error') return 'error';
      return 'warning';
    }
    if (reviewStatus?.type) {
      return ['rejected', 'changes_requested'].includes(reviewStatus.type) ? 'warning' : 'done';
    }
    return 'idle';
  }
  if (id === 'Hard Gate') {
    if (hardGateWarnings?.length) return 'error';
    if (pipelineResult) return 'done'; // 整輪跑完且無警示＝未觸發（好事，綠框）
    return 'idle';
  }
  return 'idle';
}

function a6Card(ctx) {
  const { workflowRuntime, reviewStatus } = ctx;
  if (REVIEW_DECISION_CARD[reviewStatus?.type]) {
    return REVIEW_DECISION_CARD[reviewStatus.type];
  }
  return {
    value: runtimeLabel(workflowRuntime),
    detail: workflowRuntime ? '查看報告與檢核結果，再決定是否核准' : '由人員確認內容並核准',
  };
}

function hardGateCard(ctx) {
  const { hardGateWarnings, hardGateRuntime, pipelineResult } = ctx;
  if (!hardGateWarnings?.length && pipelineResult) {
    return { value: '未觸發', detail: pipelineResult.publicationAllowed === false
      ? '前段未攔截；產稿後數值檢核禁止發布' : '前段未發現需攔截異常；仍須完成後續檢核與人工核准' };
  }
  return {
    value: runtimeLabel(hardGateRuntime),
    detail: hardGateWarnings?.length ? `${hardGateWarnings.length} 筆異常，請開啟審核查看原因` : '發現重大資料異常時，暫停流程並交由人員確認',
  };
}

function validationCard(id, result) {
  const validation = result?.numericValidation;
  if (!validation) return { value: '待執行', detail: '等待產稿後檢核', state: 'idle' };
  const cross = id === '跨報檢核';
  const checks = (validation.checks || []).filter(c => cross
    ? ['baseline', 'cross_report'].includes(c.scope)
    : ['current_source', 'intra_report', 'persistence'].includes(c.scope));
  const failed = checks.filter(c => c.status === 'failed' && ['P1', 'P2'].includes(c.severity));
  if (failed.length || (!cross && validation.summary?.unverified > 0)) return {
    value: '禁止發布', state: 'error', detail: cross ? `${failed.length} 項跨報檢核未通過`
      : `${validation.summary?.unverified ?? 0} 個數值未驗證；${failed.length} 項檢核未通過`,
  };
  if (cross && validation.baseline?.status === 'missing') return {
    value: '未比對', state: 'warning', detail: '缺少上一報核准基準；不因此阻擋發布',
  };
  if (cross && validation.baseline?.status === 'not_applicable') return {
    value: '不適用', state: 'done', detail: '第一報沒有上一報可比對',
  };
  const warnings = checks.filter(c => c.severity === 'P3' && c.status !== 'passed');
  return { value: warnings.length ? '有警示' : '通過', state: warnings.length ? 'warning' : 'done',
    detail: warnings.length ? `${warnings.length} 項待檢視` : cross ? '已比對上一報' : '當報數值檢核通過' };
}

export function buildCards(ctx) {
  const { data, logicCheck, pipelineResult } = ctx;
  const score = pipelineResult?.scorecard?.overall_weighted_score;
  // DEVLOG-060：AI judge 不可用時 scorecard 存在但沒有分數。這時要顯「未評分」，
  // 不可沿用「待執行」（看起來像還沒跑），更不可顯 0.00（那會被讀成「評過但很差」）。
  const aiUnavailable =
    pipelineResult?.scorecard?.ai_quality_status === 'AI_QUALITY_UNAVAILABLE';
  const scoreLabel = aiUnavailable
    ? '未評分'
    : score == null ? '待執行' : Number(score).toFixed(2);
  const formatGate = pipelineResult?.formatGate;
  const a6 = a6Card(ctx);
  const hardGate = hardGateCard(ctx);

  return [
    {
      id: 'A1',
      title: '蒐集雨量與風速（氣象資料採集）',
      value: data ? `${data.rainfall?.length ?? 0} 筆雨量` : '待採集',
      detail: data ? `雨量 ${data.rainfall?.length ?? 0} 筆、風速 ${data.wind?.length ?? 0} 筆` : '讀取氣象觀測資料',
    },
    {
      id: 'A2',
      title: '蒐集災情與處置（災情看板）',
      value: data ? `${data.disasters?.length ?? 0} 筆災情` : '待採集',
      detail: data?.dataStatus?.a2?.status === 'degraded'
        ? `來源受限（降級）：${data.dataStatus.a2.reason || '災情看板暫不可用'}`
        : data ? '已讀取災情資料，仍須進行後續檢核' : '讀取災情事件與處置資料',
    },
    {
      id: 'A3',
      title: '檢查資料異常（異常稽核）',
      value: logicCheck ? (logicCheck.requiresHumanReview ? '需審核' : '通過') : '待執行',
      detail: logicCheck ? `${logicCheck.warnings?.length || 0} 筆警示，供人員查證` : '檢查缺漏與不合理數值',
    },
    {
      id: 'A4',
      title: '整理本報資料（情境管理）',
      value: pipelineResult ? `${pipelineResult.evidenceChunkCount ?? 0} 筆參考資料` : '待執行',
      detail: pipelineResult ? '本報情境摘要已備妥（D-State），供草稿引用' : '整理災情脈絡與參考資料',
    },
    {
      id: 'Format Gate',
      title: '檢查格式與時效（格式驗證）',
      value: formatGate?.passed && formatGate?.violations?.some(v => v.requires_confirmation)
        ? '時效待確認' : formatGate ? (formatGate.passed ? '通過（PASS）' : '未通過（FAIL）') : '待執行',
      detail: formatGate?.passed && formatGate?.violations?.some(v => v.requires_confirmation)
        ? `${formatGate.violations.filter(v => v.requires_confirmation).length} 筆待確認；允許繼續產稿`
        : formatGate ? `${formatGate.failures?.length || 0} 筆未通過` : '欄位、格式與時效檢查',
    },
    {
      id: 'A5',
      title: '撰寫報告草稿（草稿生成）',
      value: pipelineResult?.draftReport ? '草稿完成' : '待執行',
      detail: '資料撰寫處置報告',
    },
    {
      id: '數值來源檢核', title: '核對數字與計算（數值來源與公式）', ...validationCard('數值來源檢核', pipelineResult),
    },
    {
      id: '跨報檢核', title: '比對前後報數字（上一報一致性）', ...validationCard('跨報檢核', pipelineResult),
    },
    {
      id: 'Agent B',
      title: 'AI 檢視報告品質（品質評分）',
      value: scoreLabel,
      detail: aiUnavailable
        ? 'AI 評分未執行（前三道固定檢查不受影響）'
        : pipelineResult?.scorecard?.verdict === 'PASS' ? 'AI 品質評分通過（PASS）；仍須人工核准'
          : pipelineResult?.scorecard?.verdict === 'FAIL' ? 'AI 建議改善內容（FAIL），請查看評分明細'
            : pipelineResult?.scorecard?.verdict || '提供品質評分與改善建議',
    },
    {
      id: 'A6',
      title: '由人員確認與核准（人工審核）',
      value: a6.value,
      detail: a6.detail,
    },
    {
      id: 'Hard Gate',
      title: '重大異常暫停處理（硬性攔截）',
      value: hardGate.value,
      detail: hardGate.detail,
    },
  ].map((card) => {
    const state = stageState(card.id, ctx);
    let value = card.value;
    let detail = card.detail;
    if (!pipelineResult && ctx.pipelineStageStatus?.[card.id === '跨報檢核' ? '跨報數值檢核' : card.id]) {
      if (state === 'done') detail = '此階段已完成，等待整輪結果';
      // Agent B 'warning' has two meanings in the stream: bounded_rewrite emits it right
      // before re-running A5, and run_pipeline emits it as the FINAL status when human
      // review is required. Only the first is "rewriting"; bounded_rewrite always emits
      // A5 'done' in `finally`, so A5 still running is the reliable discriminator.
      if (card.id === 'Agent B' && state === 'warning') {
        if (ctx.pipelineStageStatus?.A5 === 'running') {
          value = '文字改善中';
          detail = '已完成初次評分，交回 A5 編修';
        } else {
          value = '需人工確認';
          detail = '評分已完成，需人工確認；等待整輪結果';
        }
      }
      if (card.id === 'Agent B' && state === 'running') detail = '品質評分／全文章節審查中';
      if (card.id === 'A5' && state === 'running' && ctx.pipelineStageStatus?.['Agent B'] === 'warning') {
        detail = '依評分回饋改善文字並檢查事實一致性';
      }
    }
    // 執行中的卡片把 value 改顯示「執行中」——只亮藍框時使用者看不出正在跑（1150711 回報）。
    if (state === 'running') value = '執行中';
    // 串流過渡：階段已完成/失敗但最終 result 尚未回來，避免「綠框＋待執行」矛盾顯示。
    else if (state === 'done' && value === '待執行') value = '完成';
    else if (state === 'error' && value === '待執行') value = '未通過';
    else if (state === 'warning' && card.id === 'Format Gate' && value === '待執行') value = '時效待確認，可繼續產稿';
    return { ...card, state, value, detail };
  });
}
