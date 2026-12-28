import { useState } from 'react';

export function currentLocalMinute() {
  const now = new Date();
  const pad = value => String(value).padStart(2, '0');
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}T${pad(now.getHours())}:${pad(now.getMinutes())}`;
}

export default function ApprovalNotesHelper({ notes, onApply, disabled, notesId }) {
  const [time, setTime] = useState(currentLocalMinute);
  const [method, setMethod] = useState('向應變中心進駐承辦人當面確認');
  const [scope, setScope] = useState('');
  const [result, setResult] = useState('通報內容仍有效，目前無新增或變更災情');
  const [custom, setCustom] = useState('');
  const [confirmed, setConfirmed] = useState(false);
  const [receipt, setReceipt] = useState('');
  const outcome = result === 'custom' ? custom.trim() : result;
  const ready = time && scope.trim() && outcome && confirmed;
  const preview = ready ? `已查證：於 ${time.replace('T', ' ')}，${method}（${scope.trim()}），確認結果：${outcome}。` : '';
  const change = setter => event => { setter(event.target.value); setConfirmed(false); setReceipt(''); };
  const apply = event => {
    if (!ready || disabled) return;
    if (notes?.trim() && !event.currentTarget.ownerDocument.defaultView.confirm('套用範本會取代下方現有的核准說明。是否取代？')) return;
    onApply?.(preview);
    setReceipt('已帶入下方說明，尚未送出核准；請再檢視內容。');
  };
  return <><fieldset className="approval-note-helper" disabled={disabled}>
    <legend>查證說明快速填寫</legend>
    <p>時間預設為開啟此區時的目前時間，可依實際查證時間修改。請先實際查證；範本不代表已完成查證，也不會自動核准。</p>
    <div className="approval-note-fields">
      <label>實際查證時間<input type="datetime-local" value={time} onChange={change(setTime)} /></label>
      <label>查證方式<select value={method} onChange={change(setMethod)}>
        <option>向應變中心進駐承辦人當面確認</option>
        <option>以電話向局處承辦人確認</option>
        <option>核對局處書面或訊息回覆</option>
      </select></label>
      <label>查證局處、對象及範圍<input value={scope} onChange={change(setScope)} placeholder="例如：社會處進駐承辦人／收容安置通報" /></label>
      <label>查證結果<select value={result} onChange={change(setResult)}>
        <option>通報內容仍有效，目前無新增或變更災情</option>
        <option>處置持續進行，原通報數據及狀態維持不變</option>
        <option value="custom">自行補充查證結果</option>
      </select></label>
    </div>
    {result === 'custom' && <label>自訂查證結果<textarea value={custom} onChange={change(setCustom)} /></label>}
    <p>若資料已變動或尚未確認，請先保存查證紀錄、聯繫局處訂正來源。不要使用「仍有效」範本。</p>
    <label className="approval-attestation"><input type="checkbox" checked={confirmed} onChange={e => setConfirmed(e.target.checked)} />我已實際完成上述查證；核准前會確認所有待查證項目均已處理。</label>
    {preview && <p className="approval-note-preview">{preview}</p>}
    <button type="button" className="primary-btn" disabled={!ready} onClick={apply}>帶入核准說明</button>
    {receipt && <p role="status">{receipt}</p>}
  </fieldset>
    {notesId && <div className="approval-notes-label-row">
      <label htmlFor={notesId}>待處理事項或核准確認說明</label>
      <button type="button" className="primary-btn" disabled={disabled || !ready} onClick={apply}>帶入上方查證內容</button>
    </div>}
    <style jsx>{`
      .primary-btn { display:inline-flex; align-items:center; justify-content:center; background:#24466e; color:#fff; border:1px solid #6085b8; border-radius:8px; padding:12px 16px; font:inherit; font-weight:700; cursor:pointer; }
      .primary-btn:hover:not(:disabled) { background:#32639a; border-color:#93c5fd; }
      .primary-btn:focus-visible { outline:3px solid #7dd3fc; outline-offset:3px; }
      .primary-btn:disabled { opacity:.55; cursor:not-allowed; }
    `}</style>
  </>;
}
