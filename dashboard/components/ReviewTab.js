import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';

// Keep the live editor in the original React tree: no copying of notes or
// approval credentials to localStorage, and callbacks update the same session.
export default function ReviewTab({ children, onClose }) {
  const tab = useRef(null);
  const [host, setHost] = useState(null);
  const open = () => {
    if (tab.current && !tab.current.closed) { tab.current.focus(); return; }
    const next = window.open('', '_blank');
    if (!next) return;
    next.document.title = 'A6 人工審核｜臺東縣 EOC';
    next.document.body.style.cssText = 'margin:0;background:#0f172a;color:#e5eef9;font-size:18px';
    const root = next.document.createElement('main');
    next.document.body.appendChild(root);
    tab.current = next;
    setHost(root);
    next.focus();
  };
  useEffect(() => {
    open();
    const warn = event => { event.preventDefault(); event.returnValue = ''; };
    const closeChild = () => { if (tab.current && !tab.current.closed) tab.current.close(); };
    window.addEventListener('beforeunload', warn);
    window.addEventListener('pagehide', closeChild);
    return () => {
      window.removeEventListener('beforeunload', warn);
      window.removeEventListener('pagehide', closeChild);
      closeChild();
    };
  }, []);
  useEffect(() => {
    if (!host) return undefined;
    const target = host.ownerDocument;
    const styles = target.createElement('style');
    target.head.appendChild(styles);
    const copyStyles = () => {
      const css = Array.from(document.styleSheets).map(sheet => {
        try { return Array.from(sheet.cssRules).map(rule => rule.cssText).join('\n'); }
        catch { return ''; }
      }).join('\n');
      const nextCss = css + '\n.a6-overlay{position:static!important;display:block!important;padding:20px!important;background:#0f172a!important}.a6-modal{width:100%!important;max-width:1800px!important;max-height:none!important;overflow:visible!important;margin:auto!important;font-size:18px!important}';
      if (styles.textContent !== nextCss) styles.textContent = nextCss;
    };
    copyStyles();
    // styled-jsx may use CSSOM insertion, which MutationObserver cannot see.
    const poll = setInterval(() => {
      if (tab.current?.closed) { setHost(null); tab.current = null; }
      else copyStyles();
    }, 700);
    return () => { clearInterval(poll); styles.remove(); };
  }, [host]);
  return <>
    <div role="status" style={{position:'fixed',inset:0,zIndex:60,background:'#0f172af2',display:'grid',placeContent:'center',gap:20,padding:32,color:'#e5eef9'}}>
      <h2>A6 人工審核</h2>
      <p>{host ? '審核已在獨立分頁開啟。請保留本頁，以維持編輯與流程連線。' : '請點選下方按鈕開啟寬版審核。瀏覽器可能已阻擋自動開啟分頁。'}</p>
      <button onClick={open} style={{padding:16,fontSize:18}}>開啟／切換至人工審核分頁</button>
      <button onClick={onClose} style={{padding:16,fontSize:18}}>返回正式產報頁</button>
    </div>
    {host && createPortal(children, host)}
  </>;
}
