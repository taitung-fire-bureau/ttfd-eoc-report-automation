const colors = {
  red: ['#fda4af', '#713845', '#361e2b'],
  orange: ['#fdba74', '#88572b', '#382c20'],
  yellow: ['#fde047', '#827124', '#33301b'],
  green: ['#6ee7b7', '#278367', '#103b32'],
  blue: ['#93c5fd', '#3b72b1', '#172e50'],
  purple: ['#d8b4fe', '#8650b5', '#302045'],
};

export default function RecordBadge({ children, tone = 'green', icon = '●', plain = false }) {
  const [color, borderColor, background] = colors[tone] || colors.green;
  return <span className={`record-badge ${plain ? 'plain' : ''}`} data-color={tone} style={{ color, borderColor, background }}>
    {icon && <span aria-hidden="true">{icon}</span>}{children}
    <style jsx>{`
      .record-badge{display:inline-flex;align-items:center;gap:9px;border:1px solid;border-radius:999px;padding:7px 14px;font-size:18px;font-weight:750;line-height:1.5;vertical-align:middle}
      .record-badge.plain{border:0;background:transparent !important;border-radius:0;padding:0}
    `}</style>
  </span>;
}
