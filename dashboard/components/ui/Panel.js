/**
 * Panel — 統一框架元件（audit §3.6）。
 *
 * 取代各 page 重複的 .panel + .panel-header 結構。
 *
 * Props:
 *   title    string|node — 標題
 *   action   node?       — 右上動作（按鈕等）
 *   children
 *   bare     bool?       — true 時去掉 padding（讓內容貼齊邊）
 */
export default function Panel({ title, action, children, bare = false }) {
    return (
        <div className={`panel ${bare ? 'panel-bare' : ''}`}>
            {(title || action) && (
                <div className="panel-header">
                    {title && <h2>{title}</h2>}
                    {action && <div className="panel-action">{action}</div>}
                </div>
            )}
            <div className={`panel-body ${bare ? 'panel-body-bare' : ''}`}>
                {children}
            </div>
            <style jsx>{`
                .panel {
                    background: rgba(255, 255, 255, 0.03);
                    border: 1px solid rgba(255, 255, 255, 0.08);
                    border-radius: 8px;
                    overflow: hidden;
                }
                .panel-header {
                    display: flex;
                    justify-content: space-between;
                    align-items: center;
                    padding: 0.8rem 1rem;
                    border-bottom: 1px solid rgba(255, 255, 255, 0.06);
                }
                .panel-header h2 {
                    margin: 0;
                    font-size: 1.1rem;
                    color: #e2e8f0;
                }
                .panel-body {
                    padding: 1rem;
                }
                .panel-body-bare { padding: 0; }
            `}</style>
        </div>
    );
}
