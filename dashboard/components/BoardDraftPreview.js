import ChapterReviewPanel from './ChapterReviewPanel';
import { renderReportHtml } from '../lib/reportMarkdown';

export default function BoardDraftPreview({ draft, onClose, inline = false }) {
  if (!draft) return inline ? <p>尚未產生 DB 草稿，請選擇事件與報次後產報。</p> : null;
  return <div className="preview-host" data-inline={inline} style={inline ? {width:'100%'} : {position:'fixed',inset:0,background:'#020617cc',display:'flex',justifyContent:'center',alignItems:'center',zIndex:1200,padding:16}}><section role={inline ? 'region' : 'dialog'} aria-modal={inline ? undefined : true} aria-label="DB 草稿預覽" className="preview" style={inline ? {width:'100%',maxHeight:'none',padding:16,fontSize:18} : undefined}>
    <header><h2>DB 草稿預覽與逐章建議</h2>{!inline && <button onClick={onClose}>關閉 DB 草稿</button>}</header>
    <p>此入口僅產生未核准草稿。逐章建議不代表來源檢核或人工核准通過；正式發布請使用採集產報與 A6 流程。</p>
    <p>審查紀錄：{draft.reviewId || '未提供'}</p>
    <ChapterReviewPanel review={draft.chapterReview} />
    <details><summary>展開 DB 草稿全文</summary><div className="body" dangerouslySetInnerHTML={{ __html: renderReportHtml(draft.md) }} /></details>
    <footer style={inline ? {position:'static'} : undefined}>{draft.downloadToken && <a href={`/api/board/download?token=${encodeURIComponent(draft.downloadToken)}`}>下載未核准草稿</a>}{!inline && <button onClick={onClose}>關閉 DB 草稿</button>}</footer>
    <style jsx>{`
      .preview-host[data-inline="true"] .preview{width:100%;max-height:none;padding:16px;font-size:18px}.preview-host[data-inline="true"] .body{max-height:70vh}.preview-host[data-inline="true"] footer{position:static}.preview-host[data-inline="true"] h2{font-size:24px}
      .preview-host[data-inline="false"]{position:fixed;inset:0;background:#020617cc;display:flex;justify-content:center;align-items:center;z-index:1200;padding:16px}
      .preview{background:#101c30;color:#dbeafe;border:1px solid #415779;border-radius:16px;padding:24px;width:min(1200px,96vw);max-height:90vh;overflow:auto;text-align:left;overflow-wrap:anywhere}
      header,footer{display:flex;gap:12px;justify-content:space-between;align-items:center;flex-wrap:wrap}h2{margin:0}p{line-height:1.7}summary{cursor:pointer;padding:12px}
      .body{max-height:55vh;overflow:auto;padding:16px;background:#0b1220}.body :global(table){border-collapse:collapse}.body :global(td),.body :global(th){border:1px solid #415779;padding:8px}
      footer{position:sticky;bottom:-24px;background:#101c30;padding:16px 0}button,a{border:1px solid #6085b8;border-radius:8px;padding:10px 16px;background:#24466e;color:#fff;cursor:pointer}
    `}</style>
  </section></div>;
}
