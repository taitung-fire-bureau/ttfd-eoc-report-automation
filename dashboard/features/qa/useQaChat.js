import { useState } from 'react';
import { askQa, sendFeedback, UNIFIED_WELCOME_MESSAGE } from './qaClient';

export default function useQaChat() {
    const [messages, setMessages] = useState([UNIFIED_WELCOME_MESSAGE]);
    const [input, setInput] = useState('');
    const [loading, setLoading] = useState(false);
    const ask = async () => {
        const question = input.trim();
        if (!question || loading) return;
        setInput('');
        setMessages((prev) => [...prev, { role: 'user', text: question, sources: [] }]);
        setLoading(true);
        const reply = await askQa(question, 'auto');
        setMessages((prev) => [...prev, { ...reply, question }]);
        setLoading(false);
    };
    const rate = async (index, rating) => {
        const m = messages[index];
        if (!m || !m.question || m.rated || m.error) return;
        setMessages((prev) => prev.map((v, i) => i === index ? { ...v, rated: rating } : v));
        await sendFeedback({ question: m.question, rating, matched: !m.refused,
            degraded: !!m.degraded, sources: m.sources || [],
            collection: m.collection || 'auto', sourceVersion: m.sourceVersion });
    };
    return { messages, input, setInput, loading, ask, rate };
}
