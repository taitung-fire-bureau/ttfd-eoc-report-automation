// 教育訓練 QA 機器人漂浮視窗（DEVLOG-034；2026-06-13 搬入 features/qa/）。
// 右下角漂浮圓鈕 → 展開聊天面板；回答來自 /api/qa（RAG over 機關教育訓練 PPTX）。
// 配色沿用 PipelineHomeTemplate 戰情室深色系（#0f172a / #111b2e / #2563eb / #f4b22f）。
// 狀態與 API 呼叫在 useQaChat / qaClient，此檔只剩 UI。
import { useEffect, useRef, useState } from 'react';

import useQaChat from './useQaChat';
import { formatSourceChip } from './sources';

export default function QaWidget() {
    const [open, setOpen] = useState(false);
    const { messages, input, setInput, loading, ask, rate } = useQaChat();
    const listRef = useRef(null);

    useEffect(() => {
        if (listRef.current) {
            listRef.current.scrollTop = listRef.current.scrollHeight;
        }
    }, [messages, loading, open]);

    const onKeyDown = (e) => {
        if (e.key === 'Enter' && !e.shiftKey) {
            e.preventDefault();
            ask();
        }
    };

    return (
        <div className="qa-root" data-testid="qa-widget">
            {open && (
                <div className="qa-panel" data-testid="qa-panel">
                    <div className="qa-header">
                        <span className="qa-title">📖 教育訓練 QA</span>
                        <button
                            type="button"
                            className="qa-close"
                            aria-label="關閉問答視窗"
                            onClick={() => setOpen(false)}
                        >
                            ✕
                        </button>
                    </div>
                    <div className="qa-collection">EOC 系統操作・EMIC 教育訓練，自動查找教材</div>
                    <div className="qa-messages" ref={listRef}>
                        {messages.map((m, i) => (
                            <div key={i} className={`qa-msg ${m.role}`}>
                                {m.degraded && (
                                    <div className="qa-degraded">⚠ 以下提供手冊原文供核對</div>
                                )}
                                <div className={`qa-bubble ${m.role}${m.refused ? ' refused' : ''}${m.error ? ' error' : ''}`}>
                                    {m.text}
                                </div>
                                {m.sources && m.sources.length > 0 && (
                                    <div className="qa-sources" data-testid="qa-sources">
                                        {m.sources.map((s, j) => {
                                            const { label, title } = formatSourceChip({ ...s, document_title: s.document_title || 'EMIC 教育訓練' });
                                            return (
                                                <span key={j} className="qa-source-chip" title={title}>
                                                    {label}
                                                </span>
                                            );
                                        })}
                                    </div>
                                )}
                                {m.question && !m.error && (
                                    m.rated ? (
                                        <div className="qa-fb-done">感謝回饋 🙏</div>
                                    ) : (
                                        <div className="qa-fb" data-testid="qa-feedback">
                                            <button type="button" aria-label="這個回答有幫助" onClick={() => rate(i, 'up')}>👍</button>
                                            <button type="button" aria-label="這個回答沒幫助" onClick={() => rate(i, 'down')}>👎</button>
                                        </div>
                                    )
                                )}
                            </div>
                        ))}
                        {loading && (
                            <div className="qa-msg bot">
                                <div className="qa-bubble bot qa-loading" data-testid="qa-loading">
                                    查手冊中<span className="dots"><i>.</i><i>.</i><i>.</i></span>
                                </div>
                            </div>
                        )}
                    </div>
                    <div className="qa-inputrow">
                        <textarea
                            data-testid="qa-input"
                            value={input}
                            rows={1}
                            placeholder="例如：Agent B 為什麼 FAIL？"
                            onChange={(e) => setInput(e.target.value)}
                            onKeyDown={onKeyDown}
                            disabled={loading}
                        />
                        <button
                            type="button"
                            data-testid="qa-send"
                            onClick={ask}
                            disabled={loading || !input.trim()}
                        >
                            送出
                        </button>
                    </div>
                </div>
            )}
            <button
                type="button"
                className="qa-fab"
                data-testid="qa-fab"
                aria-label="開啟教育訓練 QA 機器人"
                onClick={() => setOpen((v) => !v)}
            >
                {open ? '✕' : '📖'}
            </button>
            <style jsx>{`
                .qa-root {
                    position: fixed;
                    right: 24px;
                    bottom: 24px;
                    z-index: 1200;
                    display: flex;
                    flex-direction: column;
                    align-items: flex-end;
                    gap: 12px;
                    font-family: inherit;
                }
                .qa-fab {
                    width: 56px;
                    height: 56px;
                    border-radius: 50%;
                    border: 1px solid #2c4a73;
                    background: linear-gradient(135deg, #173152, #0f2037);
                    color: #e5eef9;
                    font-size: 24px;
                    cursor: pointer;
                    box-shadow: 0 6px 18px rgba(0, 0, 0, 0.45);
                    transition: transform 0.15s ease, box-shadow 0.15s ease;
                }
                .qa-fab:hover {
                    transform: scale(1.06);
                    box-shadow: 0 8px 22px rgba(37, 99, 235, 0.45);
                }
                .qa-panel {
                    width: min(680px, calc(100vw - 48px));
                    height: min(760px, calc(100vh - 120px));
                    height: min(760px, calc(100dvh - 120px));
                    box-sizing: border-box;
                    display: flex;
                    flex-direction: column;
                    background: #0f172a;
                    border: 1px solid #2c4a73;
                    border-radius: 14px;
                    overflow: hidden;
                    box-shadow: 0 12px 36px rgba(0, 0, 0, 0.55);
                }
                .qa-header {
                    flex-shrink: 0;
                    display: flex;
                    align-items: center;
                    justify-content: space-between;
                    padding: 10px 14px;
                    background: linear-gradient(135deg, #173152, #0f2037);
                    border-bottom: 1px solid #1e3a5f;
                }
                .qa-title {
                    color: #dbeafe;
                    font-weight: 700;
                    font-size: 14px;
                }
                .qa-close {
                    background: none;
                    border: none;
                    color: #8db5df;
                    font-size: 14px;
                    cursor: pointer;
                }
                .qa-collection {
                    flex-shrink: 0;
                    display: flex;
                    align-items: center;
                    gap: 10px;
                    padding: 10px 14px;
                    color: #bfdbfe;
                    font-size: 13px;
                }
                .qa-collection select {
                    flex: 1;
                    min-width: 0;
                    background: #121d31;
                    color: #e5eef9;
                    border: 1px solid #2c4a73;
                    border-radius: 6px;
                    padding: 6px;
                }
                .qa-messages {
                    min-height: 0;
                    flex: 1;
                    overflow-y: auto;
                    padding: 12px;
                    display: flex;
                    flex-direction: column;
                    gap: 10px;
                    background: #111b2e;
                }
                .qa-msg {
                    display: flex;
                    flex-direction: column;
                    gap: 4px;
                }
                .qa-msg.user {
                    align-items: flex-end;
                }
                .qa-bubble {
                    max-width: 88%;
                    padding: 8px 12px;
                    border-radius: 12px;
                    font-size: 15px;
                    line-height: 1.75;
                    white-space: pre-wrap;
                    word-break: break-word;
                }
                .qa-bubble.bot {
                    background: #121d31;
                    border: 1px solid #1e3a5f;
                    color: #e5eef9;
                }
                .qa-bubble.user {
                    background: #2563eb;
                    color: #fff;
                }
                .qa-bubble.refused {
                    border-color: #f4b22f;
                    color: #fde68a;
                }
                .qa-bubble.error {
                    border-color: #7f1d1d;
                    color: #fecaca;
                }
                .qa-degraded {
                    font-size: 11px;
                    color: #fde68a;
                }
                .qa-sources {
                    display: flex;
                    flex-wrap: wrap;
                    gap: 4px;
                }
                .qa-source-chip {
                    font-size: 11px;
                    color: #bfdbfe;
                    background: #13273d;
                    border: 1px solid #1e3a5f;
                    border-radius: 999px;
                    padding: 2px 8px;
                    max-width: 100%;
                    overflow: hidden;
                    text-overflow: ellipsis;
                    white-space: nowrap;
                    cursor: default;
                }
                .qa-fb {
                    display: flex;
                    gap: 6px;
                    margin-top: 2px;
                }
                .qa-fb button {
                    background: none;
                    border: 1px solid #1e3a5f;
                    border-radius: 8px;
                    cursor: pointer;
                    font-size: 12px;
                    padding: 1px 7px;
                }
                .qa-fb-done {
                    font-size: 11px;
                    color: #8db5df;
                }
                .qa-loading .dots i {
                    font-style: normal;
                    animation: qaBlink 1.2s infinite;
                }
                .qa-loading .dots i:nth-child(2) { animation-delay: 0.2s; }
                .qa-loading .dots i:nth-child(3) { animation-delay: 0.4s; }
                @keyframes qaBlink {
                    0%, 60%, 100% { opacity: 0.2; }
                    30% { opacity: 1; }
                }
                .qa-inputrow {
                    flex-shrink: 0;
                    display: flex;
                    gap: 8px;
                    padding: 10px;
                    border-top: 1px solid #1e3a5f;
                    background: #0f172a;
                }
                .qa-inputrow textarea {
                    flex: 1;
                    resize: none;
                    background: #121d31;
                    border: 1px solid #1e3a5f;
                    border-radius: 8px;
                    color: #e5eef9;
                    font-size: 13px;
                    padding: 8px 10px;
                    font-family: inherit;
                }
                .qa-inputrow button {
                    background: #2563eb;
                    border: none;
                    border-radius: 8px;
                    color: #fff;
                    font-size: 13px;
                    padding: 0 16px;
                    cursor: pointer;
                }
                .qa-inputrow button:disabled {
                    opacity: 0.45;
                    cursor: not-allowed;
                }
            `}</style>
        </div>
    );
}
