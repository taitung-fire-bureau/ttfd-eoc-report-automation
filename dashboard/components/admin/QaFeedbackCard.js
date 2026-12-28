/**
 * QaFeedbackCard — QA 使用者回饋審核佇列（T8，DEVLOG-035）。
 *
 * 自包覆：抓 /api/qa-feedback（admin GET）顯示總回饋數、待檢視 👎 數，與近期 👎 問題預覽。
 * 明確定位為「審核佇列」——人工檢視後決定是否調整手冊/門檻，**系統不自動學習、不改 KB**。
 * 沿用 KpiTab 既有 kpi-card/kpi-grid/kpi-notes 全域樣式。
 */
import { useEffect, useState } from 'react';
import { NETWORK_ERROR_MESSAGE, serverErrorMessage } from '../../lib/userMessages';

export default function QaFeedbackCard() {
    const [data, setData] = useState(null);
    const [error, setError] = useState(null);

    useEffect(() => {
        let alive = true;
        fetch('/api/qa-feedback')
            .then((r) => r.json())
            .then((d) => {
                if (!alive) return;
                if (d.success) setData(d);
                else setError(serverErrorMessage(d, '讀取失敗'));
            })
            .catch((e) => { if (alive) setError(NETWORK_ERROR_MESSAGE); });
        return () => { alive = false; };
    }, []);

    return (
        <>
            <h3 className="kpi-section-title">QA 使用者回饋（審核佇列 · 不自動學習）</h3>
            <div className="kpi-grid">
                {error ? (
                    <div className="kpi-card">
                        <div className="kpi-label">回饋狀態</div>
                        <div className="kpi-value">—</div>
                        <div className="kpi-hint">{error}</div>
                    </div>
                ) : !data ? (
                    <div className="kpi-card">
                        <div className="kpi-label">回饋狀態</div>
                        <div className="kpi-value">載入中…</div>
                    </div>
                ) : (
                    <>
                        <div className="kpi-card">
                            <div className="kpi-label">總回饋數</div>
                            <div className="kpi-value">{data.total}</div>
                        </div>
                        <div className="kpi-card">
                            <div className="kpi-label">👎 待人工檢視</div>
                            <div className="kpi-value" style={{ color: data.downCount ? '#f4b22f' : '#34d399' }}>{data.downCount}</div>
                            <div className="kpi-hint">檢視後決定是否調整手冊/門檻；系統不自動改 KB</div>
                        </div>
                    </>
                )}
            </div>
            {data && data.items && data.items.length > 0 && (
                <div className="kpi-notes">
                    <h4>近期 👎 問題（去識別化預覽）</h4>
                    <ul>
                        {data.items.slice(0, 8).map((it, i) => (
                            <li key={i}>
                                {it.collection === 'auto' ? '自動查找／待釐清' : it.collection === 'eoc' ? 'EOC 系統操作' : 'EMIC 教育訓練'} · {it.questionPreview || '(無預覽)'} · 第 {(it.slides || []).join('/') || '—'} 頁
                                {it.degraded ? ' · 降級' : ''}
                            </li>
                        ))}
                    </ul>
                </div>
            )}
        </>
    );
}
