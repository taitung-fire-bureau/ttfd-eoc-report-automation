import Head from 'next/head';
import { useEffect, useState } from 'react';
import { useAuth } from '../contexts/AuthContext';
import QuickReportDraft from '../components/QuickReportDraft';
import { NETWORK_ERROR_MESSAGE } from '../lib/userMessages';

export default function QuickHome() {
  const { user, loading, logout } = useAuth();
  const [events, setEvents] = useState([]);
  const [event, setEvent] = useState('');
  const [seqs, setSeqs] = useState([]);
  const [seq, setSeq] = useState('');
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  useEffect(() => {
    if (!user) return;
    const controller = new AbortController();
    setPending(true);
    fetch('/api/board/events', { signal: controller.signal })
      .then(async response => {
        const result = await response.json();
        if (!response.ok || !result.ok) {
          if (!controller.signal.aborted) setError('無法讀取看板事件，請聯絡管理人員檢查資料連線。');
          return;
        }
        setEvents(result.events || []);
      }).catch(() => { if (!controller.signal.aborted) setError(NETWORK_ERROR_MESSAGE); })
      .finally(() => { if (!controller.signal.aborted) setPending(false); });
    return () => controller.abort();
  }, [user]);
  useEffect(() => {
    setSeqs([]); setSeq('');
    if (!event) return;
    const controller = new AbortController();
    setPending(true); setError('');
    fetch(`/api/board/seqs?event=${encodeURIComponent(event)}`, { signal: controller.signal })
      .then(async response => {
        const result = await response.json();
        if (!response.ok || !result.ok) {
          if (!controller.signal.aborted) setError('無法讀取此事件報次，請稍後重試。');
          return;
        }
        setSeqs(result.seqs || []);
      }).catch(() => { if (!controller.signal.aborted) setError(NETWORK_ERROR_MESSAGE); })
      .finally(() => { if (!controller.signal.aborted) setPending(false); });
    return () => controller.abort();
  }, [event]);
  if (loading || !user) return <main aria-busy="true">正在確認登入狀態…</main>;
  return <>
    <Head><title>快速產報｜臺東縣消防局</title></Head>
    <main className="quick-home">
      <header><div><p>臺東縣消防局</p><h1>快速產報</h1></div><div>{user.displayName || user.username} <button onClick={logout}>登出</button></div></header>
      <p>選擇事件與報次，視需要匯入 EMIC A3a，再產生草稿及下載 Word／未結案件 Excel。</p>
      <p className="notice">本入口產出未核可草稿，未執行跨來源比對、跨報檢核與 AI 評分，不得直接作為正式發布版本。</p>
      <section className="selectors" aria-label="報告事件與報次">
        <label>看板事件<select value={event} onChange={e => setEvent(e.target.value)} disabled={pending}>
          <option value="">不選事件（僅產生章節骨架）</option>
          {events.map(item => <option key={item.id} value={item.title}>{item.title}</option>)}
        </select></label>
        <label>報次<select value={seq} onChange={e => setSeq(e.target.value)} disabled={!event || pending}>
          <option value="">最新看板報次</option>
          {seqs.map(item => <option key={item.seq} value={item.seq}>第 {item.seq} 報（{item.cutoff}）</option>)}
        </select></label>
      </section>
      {pending && <p role="status">正在讀取看板…</p>}
      {error && <p role="alert">{error}</p>}
      {!pending && <QuickReportDraft key={`${user.id}:${event}:${seq}`} user={user} event={event} seq={seq ? Number(seq) : null} />}
    </main>
    <style jsx>{`
      .quick-home{max-width:1120px;margin:0 auto;padding:32px 24px;color:#e5edf6;line-height:1.7}
      header{display:flex;justify-content:space-between;align-items:center;gap:20px}h1{margin:0;font-size:30px}header p{margin:0;color:#b5c7d9}
      button,select{font:inherit;border:1px solid #52667b;border-radius:8px;padding:10px;background:#132338;color:#edf4fb}
      button{cursor:pointer;margin-left:12px}.notice{background:#352f1c;border:1px solid #77633b;padding:12px 16px;border-radius:8px;color:#f7df9a}
      .selectors{display:flex;gap:20px;margin:24px 0}.selectors label{flex:1;display:flex;flex-direction:column;gap:8px}select{width:100%;min-width:0}
      [role=alert]{color:#ffbdbd}button:focus-visible,select:focus-visible{outline:3px solid #67e8f9;outline-offset:3px}
      @media(max-width:680px){.selectors,header{flex-direction:column;align-items:stretch}.quick-home{padding:20px 14px}}
    `}</style>
  </>;
}
