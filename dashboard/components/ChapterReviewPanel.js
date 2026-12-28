import { useEffect, useRef } from 'react';

export default function ChapterReviewPanel({ review }) {
  const allDetails = useRef(null);
  const chapterDetails = useRef({});
  const chapters = review?.chapters || [];
  const needsAttention = chapters.filter(chapter => chapter.findings.length > 0);
  const findingCount = needsAttention.reduce((total, chapter) => total + chapter.findings.length, 0);
  const scores = chapters.map(chapter => Number(chapter.score)).filter(Number.isFinite);
  useEffect(() => {
    if (allDetails.current) allDetails.current.open = false;
    Object.values(chapterDetails.current).forEach(element => { if (element) element.open = false; });
  }, [review]);
  const showChapter = id => {
    if (allDetails.current) allDetails.current.open = true;
    const target = chapterDetails.current[id];
    if (target) {
      target.open = true;
      target.querySelector('summary')?.focus({ preventScroll: true });
      target.scrollIntoView?.({ behavior: 'smooth', block: 'nearest' });
    }
  };
  return <section className="chapter-review" aria-label="逐章表達品質與改善建議">
    <h4>逐章表達品質與改善建議</h4>
    <p className="note">評估文字清楚度與段落組織，供人工參考；不代表事實已查證，不會自動修改或核准報告。</p>
    {!review ? <p>本次紀錄尚無逐章建議。重新產報後才會建立，舊草稿不會自動更新。</p>
      : review.status !== 'completed' ? <p role="status">逐章建議未完成：{review.reason || '模型未提供有效結果'}。原有整體品質評分仍保留。</p>
      : <>
        <p className="note">共 {chapters.length} 章 · 模型：{review.model} · 耗時 {review.elapsed_seconds} 秒。</p>
        {review.review_mode === 'changed_chapters' && <p className="note">本次重評 {review.reviewed_chapters} 章；沿用未修改的 {review.reused_chapters} 章。沿用結果的模型：{review.reused_evidence?.model}。整體品質評分仍另行檢查全文。</p>}
        <div className="review-overview" aria-label="章節審查摘要">
          <p className="overview-title">{needsAttention.length
            ? `${needsAttention.length} 章有改善建議，共 ${findingCount} 項；其餘 ${chapters.length - needsAttention.length} 章未提出建議。`
            : `本次 ${chapters.length} 章均未提出具體改善建議；仍請人工確認內容。`}</p>
          {scores.length > 0 && <p className="note">各章表達清楚度：{Math.min(...scores).toFixed(2)}～{Math.max(...scores).toFixed(2)}（滿分 1.00）。此為文字審查結果，不代表核准狀態。</p>}
          {needsAttention.length > 0 && <ul className="attention-list">{needsAttention.map(chapter => <li key={chapter.id}>
            <div className="attention-heading"><strong>{chapter.title}</strong><span>清楚度 {Number(chapter.score).toFixed(2)} · {chapter.findings.length} 項</span></div>
            <p className="brief">{chapter.findings.map(finding => finding.reason).join('；')}</p>
            <p className="brief">建議：{chapter.findings.map(finding => finding.suggestion).join('；')}</p>
            <button type="button" onClick={() => showChapter(chapter.id)}>查看「{chapter.title}」修改建議</button>
          </li>)}</ul>}
        </div>
        <details className="all-chapters" ref={allDetails}>
          <summary>查看 {chapters.length} 章評分與建議明細（點選展開／收合）</summary>
        {chapters.map(chapter => <details key={chapter.id} ref={element => { chapterDetails.current[chapter.id] = element; }}>
          <summary tabIndex={0}><span>{chapter.title}{chapter.evaluation === 'reused' ? '（沿用原評估）' : chapter.evaluation === 'reevaluated' ? '（本次重評）' : ''}</span><span className="score">表達清楚度 {Number(chapter.score).toFixed(2)} · {chapter.findings.length ? `${chapter.findings.length} 項建議` : '無改善建議'}</span></summary>
          {!chapter.findings.length ? <p>{chapter.evaluation === 'reused' ? '沿用的原評估' : '本次 AI'}未提出具體改善建議；仍請人工確認內容。</p> : <ol>{chapter.findings.map((finding, index) => <li key={`${chapter.id}-${index}`}>
            <p><strong>原文（第 {finding.line} 行）</strong></p><blockquote>{finding.quote}</blockquote>
            <p><strong>原因：</strong>{finding.reason}</p><p><strong>建議：</strong>{finding.suggestion}</p>
          </li>)}</ol>}
        </details>)}
        </details>
      </>}
    <style jsx>{`
      .chapter-review{background:#13253e;border:1px solid #355778;border-radius:12px;padding:16px;margin:16px 0;color:#dbeafe;text-align:left}
      h4{margin:0;font-size:17px}.note{color:#a7c1dd;font-size:15px;line-height:1.6}
      details{margin-top:10px;border:1px solid #36516d;border-radius:8px;padding:12px;overflow-wrap:anywhere}
      summary{cursor:pointer;line-height:1.7;color:#bfdbfe}.score{display:block;color:#fcd68c;font-size:15px;margin-left:18px}
      .review-overview{margin-top:12px;padding:12px 14px;background:#0e192b;border:1px solid #36516d;border-radius:10px}.overview-title{font-weight:600;margin:0}
      .attention-list{list-style:none;padding:0 6px 0 0;margin:12px 0 0;max-height:320px;overflow-y:auto}.attention-list li{border-top:1px solid #36516d;padding-top:12px;margin-top:12px}
      .attention-heading{display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap}.attention-heading span{font-size:15px;color:#fcd68c}
      .brief{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;color:#bed0e5;font-size:16px;margin:8px 0}
      button{background:#24466e;color:#e0edff;border:1px solid #6085b8;border-radius:8px;padding:8px 12px;cursor:pointer;text-align:left;white-space:normal;overflow-wrap:anywhere}
      button:focus-visible,summary:focus-visible{outline:2px solid #fbbf24;outline-offset:3px}.all-chapters>summary{font-weight:600}
      ol{padding-left:28px}li{margin:16px 0}p{line-height:1.6}blockquote{margin:8px 0;border-left:3px solid #649acb;padding:8px 12px;background:#0e192b;white-space:pre-wrap;max-height:180px;overflow:auto}
    `}</style>
  </section>;
}
