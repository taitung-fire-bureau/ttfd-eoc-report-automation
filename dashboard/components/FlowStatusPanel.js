import { useEffect, useState } from 'react';

const GROUPS = [
  { title: '資料採集與稽核', note: 'A1、A2 為兩類採集資料，完成後進入異常稽核', ids: ['A1', 'A2', 'A3'] },
  { title: '整理資料與產稿', note: '整理脈絡 → 格式與時效檢查 → 產生草稿', ids: ['A4', 'Format Gate', 'A5'] },
  { title: '產稿後檢核', note: '核對來源與上一報，再進行 AI 品質評分', ids: ['數值來源檢核', '跨報檢核', 'Agent B'] },
  { title: '人工審核', note: '確認內容、核准或退回修正；草稿完成不代表可以發布', ids: ['A6'] },
];

export function activePhase(cards, running, collecting) {
  if (!running) return -1;
  if (collecting) return 0;
  for (let i = 2; i >= 0; i--) {
    if (cards.some(c => GROUPS[i].ids.includes(c.id) && c.state === 'running')) return i;
  }
  // 階段交接時保留在最後已啟動的階段；等待後端開始時位於產稿階段。
  return cards.some(c => GROUPS[2].ids.includes(c.id) && c.state !== 'idle') ? 2 : 1;
}

export function elapsedLabel(startedAt, now) {
  const seconds = Math.max(0, Math.floor((now - startedAt) / 1000));
  return `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`;
}

export default function FlowStatusPanel({ cards, pipelineResult, reviewStatus, alertCards = [], running = false, collecting = false, startedAt }) {
  const [now, setNow] = useState(null);
  const [finishedRun, setFinishedRun] = useState(null);
  const currentPhase = activePhase(cards, running, collecting);
  useEffect(() => {
    if (!startedAt) { setFinishedRun(null); return undefined; }
    if (!running) {
      setFinishedRun(previous => previous?.startedAt === startedAt && !previous.endedAt
        ? { ...previous, endedAt: Date.now() } : previous);
      return undefined;
    }
    setFinishedRun({ startedAt, phase: currentPhase, endedAt: null });
    setNow(Date.now());
    const timer = setInterval(() => setNow(Date.now()), 250);
    return () => clearInterval(timer);
  }, [running, startedAt, currentPhase]);
  const stopped = !running && finishedRun?.startedAt === startedAt && Boolean(finishedRun?.endedAt);
  const badgePhase = stopped ? finishedRun.phase : currentPhase;
  const gate = cards.find(c => c.id === 'Hard Gate');
  const blocked = pipelineResult?.publicationAllowed === false;
  const returned = ['changes_requested', 'rejected'].includes(reviewStatus?.type);
  const approved = reviewStatus?.type === 'approved';
  const publication = returned ? '需修正' : blocked ? '禁止發布' : approved ? '已核准' : pipelineResult?.draftReport ? '等待人工審核' : '尚未產稿';
  return <section className="flow-panel">
    <header><div><h2>產報流程</h2><p>先看下方審核與發布狀態，再由上往下查看進度。括號保留原名稱，A1–A6 為流程代號。</p></div><span className="legend">灰：尚未執行　藍：執行中　綠：階段完成<br />橙：需留意或確認　紅：異常，請查看原因</span></header>
    <div className="overview">
      <div id="stage-Hard Gate" className={`summary gate-summary state-${gate?.state || 'idle'} ${gate?.state === 'error' ? 'danger' : ''}`}>
        <span>重大異常暫停處理（硬性攔截／Hard Gate）</span><strong>{gate?.value || '尚未啟動'}</strong>
        <p>{gate?.detail || '尚無攔截紀錄'}</p>
      </div>
      <div className={`summary ${blocked ? 'danger' : returned ? 'attention' : ''}`}>
        <span>目前審核與發布狀態</span><strong>{publication}</strong>
        <p>{blocked ? '數值檢核未通過，不能核准發布。' : returned ? '請依待辦說明查證、訂正來源並重新產報。' : approved ? '人工已核准本版本；此處不代表已對外發布。' : '須完成檢核與人工核准後才能正式發布；綠框僅表示該階段完成。'}</p>
      </div>
    </div>
    {GROUPS.map((group, i) => <section className="phase" key={group.title}>
      <div className="phase-heading"><span className="number">{String(i + 1).padStart(2, '0')}</span><div><div className="phase-title"><h3>{group.title}</h3>
        {badgePhase === i && <span className={`running-badge ${stopped ? 'stopped' : ''}`} aria-label={stopped ? '本次執行總耗時' : '目前執行階段'}
          title="從本次開始執行到流程結束的時間，不包含後續人工審核等待時間">
          <svg className="runner" viewBox="0 0 48 48" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="3.5" strokeLinecap="round" strokeLinejoin="round">
            <g className="limb back-arm"><path d="M26 18 L30 27 L38 23" /></g>
            <g className="limb back-leg"><path d="M23 29 L16 36 L9 33" /></g>
            <path d="M28 15 L23 29" />
            <circle cx="31" cy="8" r="4" fill="currentColor" stroke="none" />
            <path d="M34 8 L37 10 L34 11" strokeWidth="2" />
            <g className="limb front-arm"><path d="M26 18 L32 25 L39 20" /></g>
            <g className="limb front-leg"><path d="M23 29 L31 35 L27 44" /></g>
          </svg><span>{stopped ? '本次耗時' : '產報累計'} <time>{startedAt && (stopped || now) ? elapsedLabel(startedAt, stopped ? finishedRun.endedAt : now) : '00:00'}</time>{stopped && '（已停止計時）'}</span>
        </span>}
      </div><p>{group.note}</p></div></div>
      <div className="phase-grid">{group.ids.map(id => cards.find(c => c.id === id)).filter(Boolean).map(card =>
        <article id={`stage-${card.id}`} className={`stage state-${card.state || 'idle'} ${alertCards.includes(card.id) ? 'has-alert' : ''}`} key={card.id}
          data-alert-target={alertCards.includes(card.id) ? `alerts-${card.id}` : undefined}
          role={alertCards.includes(card.id) ? 'link' : undefined}
          tabIndex={alertCards.includes(card.id) ? 0 : undefined}
          onClick={() => { if (alertCards.includes(card.id)) window.location.hash = `alerts-${encodeURIComponent(card.id)}`; }}
          onKeyDown={event => { if (alertCards.includes(card.id) && event.key === 'Enter') event.currentTarget.click(); }}>
          <div className="stage-top"><span className="stage-id">{card.id}</span><strong>{card.value}</strong></div>
          <div className="stage-body"><h4>{card.title}</h4><p className="stage-description">{card.detail}</p></div>{alertCards.includes(card.id) && <a href={`#alerts-${encodeURIComponent(card.id)}`}>查看異常明細 ↑</a>}
        </article>)}</div>
    </section>)}
    <style jsx>{`
      .flow-panel{background:#111c30;border:1px solid #26354d;border-radius:20px;padding:20px;color:#e2edfb;min-width:0;text-align:left;margin-bottom:24px}
      header{display:flex;justify-content:space-between;gap:20px;align-items:center;margin-bottom:22px}h2{font-size:22px;margin:0 0 8px}p{line-height:1.6;margin:0;color:#9bb2cf;font-size:14px}.legend{font-size:12px;color:#9bb2cf;white-space:nowrap}
      .overview{display:grid;grid-template-columns:1fr 1fr;gap:14px;padding-bottom:24px;border-bottom:1px solid #2b3952}
      .summary{padding:16px 18px;border:1px solid #3b4b64;border-radius:12px;background:#0d1728}.summary>span{display:block;color:#9bb2cf;font-size:13px}.summary>strong{display:block;font-size:21px;margin:8px 0}.danger{border-color:#ef4444;background:#301b25}.attention{border-color:#f59e0b}
      .phase{margin-top:16px}.phase-heading{display:flex;gap:12px;align-items:center;margin-bottom:10px}.number{background:#213756;color:#93c5fd;border:1px solid #385473;border-radius:10px;padding:10px;font-weight:700}.phase-heading h3{margin:0 0 4px;font-size:18px}.phase-heading p{font-size:13px}
      .phase-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px}.stage{background:#0f1726;border:2px solid #2b3952;border-radius:12px;padding:12px 16px;scroll-margin-top:24px}.stage-top{display:grid;grid-template-columns:minmax(0,1fr) auto;align-items:start;gap:8px 12px;color:#c5d8ed;font-size:14px}.stage-description{color:#d3e2f3;font-size:14px;line-height:1.5;min-width:0;overflow-wrap:anywhere}.stage-id{color:#b9d7f8}.stage-top strong{max-width:140px;overflow-wrap:anywhere;text-align:right}.stage-top strong{font-weight:500}.stage-body{display:flex;flex-direction:column;align-items:flex-start;gap:8px;margin-top:12px}.stage h4{font-size:18px;margin:0}.stage p{font-size:14px;overflow-wrap:anywhere;color:#d3e2f3}.state-done{border-color:#22c55e}.state-warning{border-color:#f59e0b}.state-error{border-color:#ef4444}.state-running{border-color:#3b82f6}.stage:target,.summary:target{outline:3px solid #facc15;outline-offset:4px}
      .phase-title{display:flex;align-items:center;gap:14px;flex-wrap:wrap}.running-badge{display:inline-flex;align-items:center;gap:8px;background:#172f50;border:1px solid #3b82f6;border-radius:20px;padding:4px 12px;color:#bfdbfe;font-size:13px;margin-bottom:5px}.running-badge time{font-variant-numeric:tabular-nums;font-weight:700}
      .gate-summary{border-width:2px}
      .runner{width:32px;height:32px;flex-shrink:0;animation:none}
      .limb{transform-box:view-box;animation:stride .6s ease-in-out infinite alternate}
      .front-leg,.back-leg{transform-origin:23px 29px}
      .front-arm,.back-arm{transform-origin:26px 18px;animation-name:arm-stride}
      .back-leg,.front-arm{animation-delay:-.6s}
      .back-arm,.back-leg{opacity:.5}
      .stopped .limb{animation:none}.stopped{background:#1c2a3f;border-color:#7896b8;color:#e2edfb}
      .has-alert{cursor:pointer}.has-alert a{display:inline-block;color:#93c5fd;font-size:13px;margin-top:12px}.has-alert:focus-visible{outline:3px solid #facc15;outline-offset:3px}
      @keyframes arm-stride{from{transform:rotate(-20deg)}to{transform:rotate(5deg)}}
      @keyframes stride{from{transform:rotate(-35deg)}to{transform:rotate(35deg)}}
      @media(prefers-reduced-motion:reduce){.limb{animation:none}}
      @media(max-width:900px){header{display:block}.legend{display:block;margin-top:12px}.phase-grid{grid-template-columns:1fr}.overview{grid-template-columns:1fr}}
    `}</style>
  </section>;
}
