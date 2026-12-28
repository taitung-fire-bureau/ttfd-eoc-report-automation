// 流程狀態卡片顯示邏輯回歸測試（DEVLOG-048/049 行為釘死；改壞會紅燈、pre-push 會擋）。
// 對應的變更編號標在各測試名稱（DEVLOG-編號）。
import { buildCards, runtimeLabel, stageState } from '../lib/pipelineCards';

const baseCtx = {
  collectStep: -1,
  data: null,
  logicCheck: null,
  schemaErrors: null,
  hardGateWarnings: [],
  pipelineRunning: false,
  pipelineResult: null,
  pipelineStageStatus: {},
  workflowRuntime: null,
  hardGateRuntime: null,
  reviewStatus: null,
  reviewDecision: null,
};

const card = (cards, id) => cards.find((c) => c.id === id);
test('freshness stays yellow from streaming through final result; blocking stays red', () => {
  const streaming = card(buildCards({ ...baseCtx, pipelineStageStatus: { 'Format Gate': 'warning' } }), 'Format Gate');
  expect(streaming.state).toBe('warning');
  expect(streaming.value).toBe('時效待確認，可繼續產稿');
  const result = { formatGate: { passed: true, violations: [{ requires_confirmation: true }] } };
  expect(stageState('Format Gate', { ...baseCtx, pipelineResult: result })).toBe('warning');
  result.formatGate.passed = false;
  expect(stageState('Format Gate', { ...baseCtx, pipelineResult: result })).toBe('error');
});

describe('running 狀態必顯示「執行中」（DEVLOG-048；藍框與文字同步）', () => {
  test('採集步驟 0：A1/A2 藍框＋執行中', () => {
    const cards = buildCards({ ...baseCtx, collectStep: 0 });
    for (const id of ['A1', 'A2']) {
      expect(card(cards, id).state).toBe('running');
      expect(card(cards, id).value).toBe('執行中');
    }
  });

  test('pipelineRunning 不代表所有尚未開始的階段都在執行', () => {
    const cards = buildCards({ ...baseCtx, pipelineRunning: true });
    for (const id of ['A4', 'Format Gate', 'A5', 'Agent B']) {
      expect(card(cards, id).state).toBe('idle');
      expect(card(cards, id).value).toBe('待執行');
    }
  });

  test('串流 liveState running 亦同', () => {
    const cards = buildCards({ ...baseCtx, pipelineStageStatus: { A5: 'running' } });
    expect(card(cards, 'A5').value).toBe('執行中');
  });
  test.each([
    ['A4', 'A4'], ['Format Gate', 'Format Gate'], ['A5', 'A5'],
    ['數值來源檢核', '數值來源檢核'], ['跨報數值檢核', '跨報檢核'], ['Agent B', 'Agent B'],
  ])('串流 %s 只點亮對應的 %s 卡片', (streamId, cardId) => {
    const cards = buildCards({ ...baseCtx, pipelineRunning: true, pipelineStageStatus: { [streamId]: 'running' } });
    expect(cards.filter(c => c.state === 'running').map(c => c.id)).toEqual([cardId]);
    expect(card(cards, cardId).value).toBe('執行中');
  });
  test('數值階段結束後保留結果，下一階段亮藍框', () => {
    const cards = buildCards({ ...baseCtx, pipelineRunning: true, pipelineStageStatus: {
      '數值來源檢核': 'error', '跨報數值檢核': 'running',
    } });
    expect(card(cards, '數值來源檢核')).toMatchObject({ state: 'error', value: '未通過' });
    expect(card(cards, '跨報檢核')).toMatchObject({ state: 'running', value: '執行中' });
  });
});

describe('串流過渡：done/error 但 result 未回，不停在「待執行」（DEVLOG-049）', () => {
  test('A4 已 done、result 未回 → 「完成」綠框', () => {
    const cards = buildCards({ ...baseCtx, pipelineRunning: true, pipelineStageStatus: { A4: 'done' } });
    expect(card(cards, 'A4').state).toBe('done');
    expect(card(cards, 'A4').value).toBe('完成');
  });

  test('Format Gate 已 error、result 未回 → 「未通過」紅框', () => {
    const cards = buildCards({ ...baseCtx, pipelineRunning: true, pipelineStageStatus: { 'Format Gate': 'error' } });
    expect(card(cards, 'Format Gate').state).toBe('error');
    expect(card(cards, 'Format Gate').value).toBe('未通過');
  });

  test('result 回來後顯示真實值不被覆寫', () => {
    const pipelineResult = { evidenceChunkCount: 29, formatGate: { passed: true, verdict: 'PASS' } };
    const cards = buildCards({ ...baseCtx, pipelineResult, pipelineStageStatus: { A4: 'done' } });
    expect(card(cards, 'A4').value).toBe('29 筆參考資料');
  });
});

describe('A6 卡片：無 runtime session 時依人工決策顯示（DEVLOG-049）', () => {
  test('核准 → 已核准＋綠框', () => {
    const cards = buildCards({ ...baseCtx, reviewStatus: { type: 'approved' } });
    expect(card(cards, 'A6').value).toBe('已核准');
    expect(card(cards, 'A6').state).toBe('done');
    expect(card(cards, 'A6').detail).toContain('人工確認完成');
  });

  test('退回 → 舊決策標籤＋橙框；修改 → 已修改＋綠框', () => {
    expect(card(buildCards({ ...baseCtx, reviewStatus: { type: 'rejected' } }), 'A6')).toMatchObject({ value: '退回／不採用（舊決策）', state: 'warning' });
    expect(card(buildCards({ ...baseCtx, reviewStatus: { type: 'modified' } }), 'A6')).toMatchObject({ value: '已修改', state: 'done' });
  });

  test('有 runtime 時維持 runtime 顯示：completed 綠框（原本永遠橙框）', () => {
    const workflowRuntime = { status: 'completed', threadId: 'thread-abc' };
    const a6 = card(buildCards({ ...baseCtx, workflowRuntime, reviewStatus: { type: 'approved' } }), 'A6');
    expect(a6.value).toBe('已核准');
    expect(a6.detail).toContain('人工確認完成');
    expect(a6.state).toBe('done');
    expect(stageState('A6', { ...baseCtx, workflowRuntime: { status: 'error' } })).toBe('error');
    expect(stageState('A6', { ...baseCtx, workflowRuntime: { status: 'pending_human_review' } })).toBe('warning');
  });

  test('未決策未啟動 → 說明後續人工確認步驟', () => {
    const a6 = card(buildCards(baseCtx), 'A6');
    expect(a6.value).toBe('尚未啟動');
    expect(a6.detail).toBe('由人員確認內容並核准');
    expect(a6.state).toBe('idle');
  });
});

describe('Hard Gate 卡片：跑完無警示 → 「未觸發」綠框（DEVLOG-049）', () => {
  test('有 pipelineResult＋無警示 → 未觸發', () => {
    const hg = card(buildCards({ ...baseCtx, pipelineResult: {} }), 'Hard Gate');
    expect(hg.value).toBe('未觸發');
    expect(hg.detail).toBe('前段未發現需攔截異常；仍須完成後續檢核與人工核准');
    expect(hg.state).toBe('done');
  });

  test('有警示 → 紅框、維持 runtime 標籤顯示', () => {
    const hg = card(buildCards({ ...baseCtx, pipelineResult: {}, hardGateWarnings: [{ message: 'x' }] }), 'Hard Gate');
    expect(hg.state).toBe('error');
    expect(hg.value).toBe('尚未啟動');
  });

  test('還沒跑流程 → 維持現狀「尚未啟動」', () => {
    const hg = card(buildCards(baseCtx), 'Hard Gate');
    expect(hg.value).toBe('尚未啟動');
    expect(hg.state).toBe('idle');
  });
});

describe('既有預設值不變（防守）', () => {
  test('初始 idle：A3~Agent B 待執行、runtimeLabel 尚未啟動', () => {
    const cards = buildCards(baseCtx);
    for (const id of ['A3', 'A4', 'Format Gate', 'A5', 'Agent B']) {
      expect(card(cards, id).value).toBe('待執行');
      expect(card(cards, id).state).toBe('idle');
    }
    expect(runtimeLabel(null)).toBe('尚未啟動');
    expect(runtimeLabel({ lastResumeResult: { status: 'resumed' } })).toBe('已繼續執行（resumed）');
  });
});

// DEVLOG-060：AI 品質提示不可用時，品質評分卡不得看起來像「還沒跑」或「評過但很差」
describe('AI 評分未執行時的品質評分卡（DEVLOG-060）', () => {
    const unavailableCtx = {
        ...baseCtx,
        pipelineResult: {
            scorecard: {
                ai_quality_status: 'AI_QUALITY_UNAVAILABLE',
                overall_weighted_score: null,
                verdict: 'NOT_ASSESSED',
            },
            humanReviewRequired: true,
        },
    };

    test('顯示「未評分」而非「待執行」', () => {
        const c = card(buildCards(unavailableCtx), 'Agent B');
        expect(c.value).toBe('未評分');
    });

    test('不得顯示成 0.00（會被讀成「評過但很差」）', () => {
        const c = card(buildCards(unavailableCtx), 'Agent B');
        expect(c.value).not.toBe('0.00');
    });

    test('說明文字要講清楚前三道固定檢查不受影響', () => {
        const c = card(buildCards(unavailableCtx), 'Agent B');
        expect(c.detail).toContain('AI 評分未執行');
        expect(c.detail).toContain('前三道固定檢查');
    });

    test('AI 正常評分時維持原本的分數顯示', () => {
        const ctx = {
            ...baseCtx,
            pipelineResult: {
                scorecard: {
                    ai_quality_status: 'AI_QUALITY_SCORED',
                    overall_weighted_score: 0.9123,
                    verdict: 'PASS',
                },
            },
        };
        const c = card(buildCards(ctx), 'Agent B');
        expect(c.value).toBe('0.91');
        expect(c.detail).toBe('AI 品質評分通過（PASS）；仍須人工核准');
    });
});

// 審查第 15 項（2026-11-14）：Agent B 串流 'warning' 有兩種意思——
// bounded_rewrite 重跑 A5 前發的「交回編修」，以及 run_pipeline 最後發的「需人工確認」。
// 只有 A5 正在跑時才是文字改善中；否則顯示成改善中會讓人以為系統還在動。
describe('Agent B 串流 warning 的兩種意思', () => {
    test('A5 重跑中 → 文字改善中', () => {
        const c = card(buildCards({ ...baseCtx, pipelineRunning: true,
            pipelineStageStatus: { A5: 'running', 'Agent B': 'warning' } }), 'Agent B');
        expect(c.state).toBe('warning');
        expect(c.value).toBe('文字改善中');
        expect(c.detail).toBe('已完成初次評分，交回 A5 編修');
    });
    test('A5 已完成（最終狀態要求人工審核）→ 需人工確認，不是改善中', () => {
        const c = card(buildCards({ ...baseCtx, pipelineRunning: true,
            pipelineStageStatus: { A5: 'done', 'Agent B': 'warning' } }), 'Agent B');
        expect(c.state).toBe('warning');
        expect(c.value).toBe('需人工確認');
        expect(c.detail).toContain('需人工確認');
    });
});
