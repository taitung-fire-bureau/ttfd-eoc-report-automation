const dimensions = [
  ['faithfulness', '來源一致性估計'],
  ['context_recall', '來源涵蓋程度估計'],
  ['answer_relevancy', '切題與表達'],
  ['coherence', '邏輯連貫性'],
];
const validScore = value => typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= 1;
const scoreText = value => validScore(value) ? value.toFixed(2) : '未記錄';

export default function ReviewScoreScope({ scorecard, revisionVersion }) {
  const available = scorecard?.ai_quality_status !== 'AI_QUALITY_UNAVAILABLE'
    && validScore(scorecard?.overall_weighted_score);
  const coverage = scorecard?.scoring_coverage;
  const version = revisionVersion ? `第 ${revisionVersion} 版修訂` : '原始草稿';
  const verdict = { PASS: '通過既有品質門檻', FAIL: '未通過既有品質門檻',
    PASS_WITH_CONDITIONS: '有條件通過既有品質門檻' }[scorecard?.verdict] || '判定未記錄';
  return <section className="score-scope" aria-label="本版 AI 評分與適用範圍">
    <h4>本版 AI 評分與適用範圍</h4>
    <p className="headline">{version} · {available
      ? `品質分數 ${scoreText(scorecard.overall_weighted_score)}／1.00 · ${verdict}`
      : '未取得有效品質分數'}</p>
    <p>這是依當次來源資料與報告內容作出的 AI 品質估計。分數不是事實正確率；通過品質門檻，不代表每項事實均已查證或已核准發布。</p>
    <div className="scope-note"><strong>逐項事實比對：尚未納入本版評分</strong>
      <p>數量單位與長文逐項比對仍在離線驗證；本版分數不包含這些實驗結果。數值來源檢核、時效查證與人工核准仍須分別完成。</p>
    </div>
    <details><summary>查看四項分數、評分範圍與模型</summary>
      <div className="score-grid">{dimensions.map(([key, label]) => <div key={key}>
        <strong>{label}</strong><span>{available ? scoreText(scorecard[key]) : '未評分'}</span>
        <small>權重：{validScore(scorecard?.rubric_snapshot?.weights?.[key])
          ? `${Math.round(scorecard.rubric_snapshot.weights[key] * 100)}%` : '未記錄'}</small>
      </div>)}</div>
      <p>模型：{scorecard?.judge_model || '此紀錄未保存模型名稱'} · 服務：{scorecard?.judge_provider || '未記錄'}</p>
      <p>評分範圍：{coverage?.status === 'completed'
        ? `完整正文${Number.isInteger(coverage.body_characters) ? ` ${coverage.body_characters.toLocaleString()} 字` : ''}；四項整體評分，非逐項事實查證。`
        : '此紀錄未確認完整正文評分範圍。'}</p>
      <p>總分門檻：{scoreText(scorecard?.passing_threshold)}；另須符合各項門檻與既有規則。逐章表達建議另列於下方，不等於這四項整體分數。</p>
      {Array.isArray(scorecard?.failed_reasons) && scorecard.failed_reasons.length > 0 &&
        <><strong>本版保存的未通過原因</strong><ol>{scorecard.failed_reasons.map((reason, index) =>
          <li key={index}>{String(reason)}</li>)}</ol></>}
    </details>
    <style jsx>{`
      .score-scope{border:1px solid #42678f;border-radius:12px;padding:18px;margin:16px 0;background:#13253e;color:#dbeafe}
      h4{margin:0;font-size:19px}.headline{font-weight:700;font-size:18px}p{line-height:1.7}
      .scope-note{border:1px solid #bd9444;border-radius:10px;padding:14px;background:#302b20;color:#f9df9a}.scope-note p{margin-bottom:0}
      details{margin-top:16px}summary{cursor:pointer;color:#a4d4ff;font-weight:700;padding:8px 0}
      .score-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px;margin-top:12px}
      .score-grid>div{display:grid;gap:8px;border:1px solid #385a7d;border-radius:8px;padding:12px}.score-grid span{font-size:22px}.score-grid small{color:#abc2dc}
      ol{padding-left:28px}li{line-height:1.7}
    `}</style>
  </section>;
}
