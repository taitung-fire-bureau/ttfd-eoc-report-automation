import ReportDiffView from './ReportDiffView';

export default function RewriteHistoryPanel({ history }) {
  if (!history) return null;
  const rounds = history.attempts || [];
  return <section className="rewrite-history" aria-label="AI 文字改善歷程">
    <h4>AI 文字改善與重新評分</h4>
    <p>最多 {history.max_attempts} 次；本次嘗試 {rounds.length} 次，採用 {history.accepted_count} 次。</p>
    <p>{history.reason}</p>
    {history.evidence_id && <p>保存紀錄：{history.evidence_id}</p>}
    <p>只改善文字，不補造數字或更改表格；最終內容仍須人工查證與核准。</p>
    {!!rounds.length && <details><summary>展開每次修改、評分與未採用原因</summary>
      <ol>{rounds.map(round => <li key={round.round}>
        <strong>第 {round.round} 次：{round.accepted ? '已採用' : '未採用，保留前版'}</strong>
        <p>分數：{round.score_before?.overall_weighted_score ?? '未評分'} → {round.score_after?.overall_weighted_score ?? '未重新評分'}</p>
        {round.proposal?.model && <p>編修模型：{round.proposal.model}</p>}
        <p>{round.reason || round.error || round.proposal?.error || (round.accepted ? '事實一致性與數值來源檢查通過，重新評分改善。' : history.reason)}</p>
        {round.semantic?.issues?.length > 0 && <ul>{round.semantic.issues.map((issue, i) => <li key={i}>{issue}</li>)}</ul>}
        {round.after && <details><summary>查看修改前後差異</summary><ReportDiffView before={round.before} after={round.after} /></details>}
      </li>)}</ol>
    </details>}
    <style jsx>{`
      .rewrite-history{border:1px solid #355778;background:#13253e;border-radius:12px;padding:18px;margin:16px 0;line-height:1.7}
      h4{font-size:18px}ol,ul{padding-left:28px}li{margin:12px 0}summary{cursor:pointer;color:#bfdbfe}p{margin:8px 0}
    `}</style>
  </section>;
}
