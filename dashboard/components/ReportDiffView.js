/**
 * ReportDiffView — 報告「修改前後」逐行對比（綠=新增 / 紅=刪除）。
 *
 * 共用元件：admin 後台（ReviewsTab）與 history 頁皆使用，避免重複實作。
 * 自帶 scoped 樣式，可放進任何頁面（不依賴外部 global CSS）。
 *
 * Props:
 *   before  改前原稿（字串或 { body }）
 *   after   改後版本（字串或 { body }）
 */
import { useMemo } from 'react';
import { diffReportLines } from '../lib/textDiff';

export default function ReportDiffView({ before, after }) {
    const { segments, summary } = useMemo(
        () => diffReportLines(before || '', after || ''),
        [before, after],
    );

    if (!before && !after) {
        return <div className="diff-empty">無報告內容可對比。</div>;
    }
    if (!before) {
        return <div className="diff-empty">此筆未保留改前原稿（屬本功能上線前的舊紀錄），無法逐段對比。</div>;
    }

    return (
        <div className="diff-view">
            <div className="diff-summary">
                <span className="diff-chip added">＋ 新增 {summary.added} 行</span>
                <span className="diff-chip removed">－ 刪除 {summary.removed} 行</span>
                <span className="diff-chip equal">未變動 {summary.unchanged} 行</span>
            </div>
            <pre className="diff-body">
                {segments.map((seg, idx) => {
                    const sign = seg.type === 'added' ? '+' : seg.type === 'removed' ? '-' : ' ';
                    return (
                        <div key={idx} className={`diff-line ${seg.type}`} style={{
                            display: 'flex', gap: '0.5rem', padding: '0 0.6rem', minHeight: '1.55em',
                            backgroundColor: seg.type === 'added' ? 'rgba(34,197,94,0.14)' : seg.type === 'removed' ? 'rgba(239,68,68,0.14)' : 'transparent',
                            color: seg.type === 'added' ? '#86efac' : seg.type === 'removed' ? '#fca5a5' : '#94a3b8',
                        }}>
                            <span className="diff-sign">{sign}</span>
                            <span className="diff-text" style={{color:'inherit', whiteSpace:'pre-wrap', flex:1}}>{seg.text || ' '}</span>
                        </div>
                    );
                })}
            </pre>

            <style jsx>{`
                .diff-empty {
                    background: rgba(255,255,255,0.03);
                    border: 1px solid #334155;
                    border-radius: 10px;
                    padding: 1rem;
                    color: #94a3b8;
                }
                .diff-summary { display: flex; gap: 0.5rem; flex-wrap: wrap; margin-bottom: 0.6rem; }
                .diff-chip { font-size: 0.8rem; padding: 0.2rem 0.6rem; border-radius: 999px; border: 1px solid transparent; }
                .diff-chip.added { background: rgba(34,197,94,0.16); color: #4ade80; border-color: rgba(34,197,94,0.35); }
                .diff-chip.removed { background: rgba(239,68,68,0.16); color: #f87171; border-color: rgba(239,68,68,0.35); }
                .diff-chip.equal { background: rgba(148,163,184,0.14); color: #cbd5e1; border-color: rgba(148,163,184,0.3); }
                .diff-body {
                    white-space: pre-wrap;
                    line-height: 1.55;
                    max-height: 460px;
                    overflow: auto;
                    margin: 0;
                    border-radius: 8px;
                    border: 1px solid #1e293b;
                    background: #0b1220;
                    font-family: Consolas, Monaco, monospace;
                }
                .diff-line { display: flex; gap: 0.5rem; padding: 0 0.6rem; }
                .diff-line :global(.diff-sign) { width: 1ch; flex: 0 0 1ch; color: #64748b; user-select: none; }
                .diff-line :global(.diff-text) { flex: 1; white-space: pre-wrap; word-break: break-word; }
                .diff-line.added { background: rgba(34,197,94,0.14); }
                .diff-line.removed { background: rgba(239,68,68,0.14); }
                .diff-line.added :global(.diff-text) { color: #86efac; }
                .diff-line.removed :global(.diff-text) { color: #fca5a5; }
                .diff-line.equal { color: #94a3b8; }
            `}</style>
        </div>
    );
}
