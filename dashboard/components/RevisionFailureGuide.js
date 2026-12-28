export default function RevisionFailureGuide({ reasons = [] }) {
  const messages = reasons.filter(value => typeof value === 'string' && value.trim());
  return <div className="failure-guide">
    <strong>需要處理的原因與下一步</strong>
    <ol>{(messages.length ? messages : ['系統未提供具體原因']).map((message, index) => {
      let action = '請先在「與原稿比較」核對新增及刪除的文字；若原因仍不清楚，保留本次檢核紀錄供管理者查明，不必反覆改字重試。';
      if (/URL|網址|about:blank/i.test(message)) action = '查看正文新增的網址，移除誤貼或測試用網址；不要只改「文字修改說明」。保存新提案後重新檢核。';
      else if (/數值|數字|來源位置|來源.*失效/.test(message)) action = '核對人數、數量及來源欄位；若事實有變更，請訂正來源後重新產報，不能只靠文字修訂解除阻擋。';
      else if (/內容修改|語意|事實|一致/.test(message)) action = '系統尚未確認修改前後的事實一致。請用「與原稿比較」查看新增／刪除文字，移除誤貼內容。只想調整排版時可僅修改空白行；正常措辭仍被擋下時，保留紀錄請管理者查明，不必為通過而反覆改字。';
      else if (/逾時|未完成|服務|回應/.test(message)) action = '此結果可能是檢核服務未完成。已保存的提案仍保留，可稍後按「重新檢核最新修訂」；持續失敗請保留紀錄供查明。';
      return <li key={index}><p><strong>系統原因：</strong>{message}</p><p><strong>建議處理：</strong>{action}</p></li>;
    })}</ol>
    <p>修改正文後請先保存提案，再重新檢核。成功建立修訂版審核卷宗後，才會顯示開啟人工審核的按鈕。</p>
    <style jsx>{`.failure-guide{padding:14px;border:1px solid #d99c32;border-radius:10px;background:#302b20;color:#fde68a;margin:12px 0}ol{padding-left:28px}p{line-height:1.7;margin:8px 0}li{margin:12px 0}`}</style>
  </div>;
}
