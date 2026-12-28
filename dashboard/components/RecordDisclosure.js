export default function RecordDisclosure({ title, children, tone = 'cyan', icon = '▦' }) {
  return <details className="record-disclosure" data-tone={tone}>
    <summary><span className="disclosure-badge"><span aria-hidden="true">{icon}</span> {title}</span><span className="disclosure-hint">點擊展開／收合</span></summary>
    <div className="disclosure-body">{children}</div>
    <style jsx>{`
      .disclosure-badge{display:inline-flex;align-items:center;gap:8px;padding:4px 12px;border:1px solid var(--accent-border,#267c85);border-radius:999px;color:var(--accent,#67e8f9);background:var(--accent-bg,#123540);font-size:14px}
      .record-disclosure{border:1px solid #30445f;border-radius:14px;background:#101c30;margin:12px 0;min-width:0}
      summary{padding:16px 18px;cursor:pointer;color:#dbeafe;font-weight:700;line-height:1.6}
      summary:focus-visible{outline:2px solid #93c5fd;outline-offset:2px;border-radius:12px}
      .disclosure-hint{font-size:12px;color:#8ca9c9;font-weight:400;margin-left:16px}
      .disclosure-body{padding:0 18px 18px;overflow-wrap:anywhere}
      .record-disclosure[open]>summary{border-bottom:1px solid #263b54;margin-bottom:16px}
    `}</style>
  </details>;
}
