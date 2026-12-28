/**
 * ReportSourcesPanel — A6 審核視窗「資料從哪來」面板（DEVLOG #3）。
 *
 * 把 A5 產出的 draft_report.sources（逐證據來源）還原成可讀清單，讓審核者判斷
 * 報告數字/段落的出處，提升核准信任度（呼應 UAT 問卷痛點「信任不足」）。
 *
 * 共用元件：admin（ReviewsTab）與 history 頁皆使用。自帶 scoped 樣式。
 *
 * Props:
 *   sources  已正規化的來源陣列（lib/reportSources.extractReportSources 產出）：
 *            [{ evidenceId, sourcePath, summary, label, agent, sourceMode, sourceSystem }]
 */
import { useState } from 'react';

export default function ReportSourcesPanel({ sources = [] }) {
    const [query, setQuery] = useState('');
    const list = Array.isArray(sources) ? sources : [];

    const filtered = list.filter(item => [item.evidenceId, item.label, item.summary, item.sourcePath].join(' ').toLowerCase().includes(query.trim().toLowerCase()));

    if (list.length === 0) {
        return (
            <div className="src-empty">
                此筆未保留結構化資料來源（屬本功能上線前的舊紀錄，或此次採集無逐證據來源）。
            </div>
        );
    }

    return (
        <div className="src-view">
            <div className="src-summary">
                <span className="src-chip">共 {list.length} 筆資料來源</span>
                <span className="src-note">摘要若含個資已依分級規則去識別化</span>
            </div>
            <label>搜尋來源<input type="search" value={query} onChange={event => setQuery(event.target.value)} placeholder="輸入單位、來源代碼或內容" /></label><p>顯示 {filtered.length}／{list.length} 筆</p><ul className="src-list">
                {filtered.map((s, idx) => (
                    <li key={s.evidenceId || idx} className="src-item">
                        <details><summary className="src-head">
                            {s.agent ? <span className="src-agent">{s.agent}</span> : null}
                            <span className="src-label">{s.label}</span>
                            {s.sourceMode ? (
                                <span className={`src-mode src-mode-${s.sourceMode}`}>
                                    {s.sourceMode === 'primary' ? '直連' : s.sourceMode === 'fallback' ? '備援' : '人工'}
                                </span>
                            ) : null}
                            <span className="src-toggle">查看摘要</span>
                            <span className="src-metadata">
                            {s.sourceSystem ? <span className="src-system mono">系統：{s.sourceSystem}</span> : null}
                            {s.evidenceId ? <span className="src-eid mono">來源編號：{s.evidenceId}</span> : null}
                            </span>
                        </summary>
                        {s.summary ? <div className="src-summary-text">{s.summary}</div> : null}
                    </details></li>
                ))}
            </ul>

            <style jsx>{`
                .src-empty {
                    background: rgba(255,255,255,0.03);
                    border: 1px solid #334155;
                    border-radius: 10px;
                    padding: 1rem;
                    color: #94a3b8;
                }
                .src-summary { display: flex; gap: 0.5rem; flex-wrap: wrap; align-items: center; margin-bottom: 0.6rem; }
                .src-chip {
                    font-size: 0.8rem; padding: 0.2rem 0.6rem; border-radius: 999px;
                    background: rgba(56,189,248,0.16); color: #38bdf8; border: 1px solid rgba(56,189,248,0.35);
                }
                .src-note { font-size: 14px; color: #b4c7dc; }
                input{display:block;width:100%;box-sizing:border-box;padding:10px;background:#0b1220;color:#e2edfb;border:1px solid #6085b8;border-radius:8px}summary{cursor:pointer}
                .src-list { max-height:360px;overflow-y:auto; list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 0.5rem; }
                .src-item {
                    border: 1px solid #1e293b; border-radius: 8px; background: #0b1220;
                    padding: 16px 18px;
                }
                .src-head { display: flex; gap: 10px 14px; align-items: center; flex-wrap: wrap; line-height:1.6; }
                .src-metadata { flex-basis:100%; display:flex; flex-wrap:wrap; gap:6px 20px; overflow-wrap:anywhere; }
                .src-toggle { margin-left:auto; color:#a8d6ff; font-size:14px; }
                details[open] .src-toggle { color:#6ee7b7; }
                summary:focus-visible { outline:2px solid #7dd3fc; outline-offset:5px; }
                .src-agent {
                    font-size: 0.72rem; font-weight: 600; padding: 0.1rem 0.45rem; border-radius: 6px;
                    background: rgba(34,197,94,0.16); color: #4ade80; border: 1px solid rgba(34,197,94,0.35);
                }
                .src-label { font-size: 18px; color: #e2e8f0; font-weight: 700; overflow-wrap:anywhere; }
                .src-mode {
                    font-size: 0.72rem; font-weight: 600; padding: 0.1rem 0.45rem; border-radius: 999px;
                    border: 1px solid transparent;
                }
                .src-mode-primary {
                    background: rgba(34,197,94,0.16); color: #4ade80; border-color: rgba(34,197,94,0.35);
                }
                .src-mode-fallback {
                    background: rgba(234,179,8,0.16); color: #facc15; border-color: rgba(234,179,8,0.35);
                }
                .src-mode-manual {
                    background: rgba(56,189,248,0.16); color: #38bdf8; border-color: rgba(56,189,248,0.35);
                }
                .src-system { font-size: 14px; color: #b4c7dc; }
                .src-eid { font-size: 14px; color: #b4c7dc; }
                .src-summary-text { margin-top:14px;padding-top:14px;border-top:1px solid #33465e;font-size:16px;color:#d0deef;line-height:1.85;overflow-wrap:anywhere;white-space:pre-wrap; }
                .mono { font-family: Consolas, Monaco, monospace; }
            `}</style>
        </div>
    );
}
