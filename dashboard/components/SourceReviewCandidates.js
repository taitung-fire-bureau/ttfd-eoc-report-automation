import { useEffect, useState } from 'react';
import ChapterSupport from './ChapterSupport';
import { NETWORK_ERROR_MESSAGE, serverErrorMessage } from '../lib/userMessages';

export default function SourceReviewCandidates({ sessionId, onReviewCandidate, refreshKey }) {
  const [result, setResult] = useState(null);
  const [error, setError] = useState('');
  const [refresh, setRefresh] = useState(0);
  useEffect(() => {
    setResult(null); setError('');
    if (!sessionId) return undefined;
    const controller = new AbortController();
    fetch(`/api/hitl/source-candidates?sessionId=${encodeURIComponent(sessionId)}`, { signal: controller.signal, cache: 'no-store' })
      .then(async response => {
        const data = await response.json();
        if (!response.ok || !data.success || data.sessionId !== sessionId) {
          if (!controller.signal.aborted) setError(serverErrorMessage(data, '無法取得本版來源提示。'));
          return;
        }
        if (!controller.signal.aborted) setResult(data);
      }).catch(() => { if (!controller.signal.aborted) setError(NETWORK_ERROR_MESSAGE); });
    return () => controller.abort();
  }, [sessionId, refresh, refreshKey]);
  const current = result?.sessionId === sessionId ? result : null;
  return <section className="source-candidates" aria-label="來源內容待確認">
    <header><h3>來源內容待確認{current ? `（${current.findings.filter(item => !item.confirmation).length} 項未登錄／共 ${current.findings.length} 項）` : ''}</h3>
      <button type="button" disabled={!sessionId} onClick={() => setRefresh(n => n + 1)}>重新整理</button></header>
    <p>以下是查證提示，尚未判定錯誤，不會自動修改報告或新增核准阻擋。未聯繫來源單位時，請保留待確認，不要填寫已完成查證。</p>
    <p className="scope">目前僅檢查部分航線名稱、日期及同單位供水戶數差異；沒有提示不代表全篇正確。</p>
    {!sessionId ? <p>尚未建立審核卷宗。</p> : error ? <p role="alert">{error}</p> : !current ? <p role="status">讀取本版來源提示中…</p> : <>
      <p>已登錄表示有保存查證紀錄，不代表疑點已排除或已核准。</p><p className="scope">本版報告：{current.runId}</p>
      <ChapterSupport key={sessionId} audit={current.chapterSupport} />
      <details className="coverage" aria-label="本次檢查範圍與限制">
        <summary className="coverage-title">本次檢查範圍與限制（點選展開／收合）</summary>
        {Array.isArray(current.coverage) && current.coverage.length ? current.coverage.map(item => <div key={item.rule}>
          <p><strong>{item.label}：</strong>{item.status === 'no_data' ? '缺少本類可檢查資料，無法判斷' : item.status === 'undetermined' ? '資料或寫法未符合本規則，無法判斷' : item.status === 'partial' ? '僅部分內容可比對，其餘無法判斷' : item.finding_count ? '已執行有限規則，有待確認提示' : '已執行有限規則，未發現本類疑點'}</p>
          <details><summary>查看限制</summary><p className="scope">{item.limits}</p></details>
        </div>) : <p>本次未取得檢查範圍資訊，無法確認涵蓋程度；請按重新整理重試。</p>}
        <p className="scope">這是三類提示規則的涵蓋情形，不是整份報告的正確率；其他章節、來源時效與實際現況仍需確認。</p>
      </details>
      {!current.findings.length && <p>目前沒有列出疑點；請先看上方哪些項目可比對、哪些無法判斷。零項不代表全部正確。</p>}
      {current.findings.map((item, index) => <details key={`${item.evidence_id}-${index}`}>
        <summary>{index + 1}. {item.department || '單位未提供'}｜{({ route_heading: '航線名稱待確認', multiple_dates: '日期待確認', water_count: '供水統計期間待確認' }[item.kind] || '來源內容待確認')}</summary>
        <p><strong>{item.confirmation ? "已登錄查證紀錄，可修改" : "尚未登錄查證紀錄"}</strong></p><p><strong>來源原文</strong></p><blockquote>{item.quote}</blockquote>
        {item.structured_source && <p className="scope">結構表影響戶數：{item.structured_source.value} 戶 · 來源：{item.structured_source.source_record_id || '未提供'} · 欄位：{item.structured_source.source_field || '未提供'} · 資料時間：{item.structured_source.observation_time || '未提供'}</p>}
        <p><strong>請確認：</strong>{item.question}</p>
        {onReviewCandidate && <button type="button" onClick={() => onReviewCandidate({ ...item, sessionId })}>{item.confirmation ? "查看／修改查證紀錄" : "前往填寫查證紀錄"}</button>}
        <p className="scope">來源代碼：{item.evidence_id || '未提供'} · 通報時間：{item.observation_time || '未提供'}</p>
        <p className="scope">{item.report_lines?.length ? `本版報告文字第 ${item.report_lines.join('、')} 行（不是 Word 頁碼）；可依上方原文在報告全文搜尋。` : item.report_location_note}</p>
      </details>)}
    </>}
    <style jsx>{`
      .source-candidates{margin-top:20px;padding:20px;border:1px solid #d69e28;border-radius:14px;background:#302718;color:#fef3c7}
      header{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}h3{margin:0;font-size:21px}p{line-height:1.7}button{padding:10px 18px;border:1px solid #749ac6;border-radius:10px;background:#24466e;color:white;font-size:16px;cursor:pointer}button:disabled{opacity:.5}
      details{border-top:1px solid #766035;padding:16px 0}summary{cursor:pointer;font-weight:700;font-size:18px}blockquote{margin:12px 0;padding:14px;border-left:3px solid #eab308;background:#192337;color:#e5eef9;white-space:pre-wrap;overflow-wrap:anywhere}.scope{font-size:14px;overflow-wrap:anywhere;color:#ddd3bc}
      .coverage{border:1px solid #766035;border-radius:10px;padding:16px;margin:16px 0;background:#192337}.coverage details{border:0;padding:0}.coverage summary{font-size:14px}.coverage .coverage-title{font-size:18px;font-weight:700}.coverage p{margin:8px 0}
    `}</style>
  </section>;
}
