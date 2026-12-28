import { renderHook, act } from '@testing-library/react';
import useQaChat from '../features/qa/useQaChat';
import { askQa } from '../features/qa/qaClient';
import { formatSourceChip } from '../features/qa/sources';
jest.mock('../features/qa/qaClient', () => ({
    UNIFIED_WELCOME_MESSAGE: { text: '統一查詢' }, askQa: jest.fn(), sendFeedback: jest.fn(),
}));
test('both systems use one conversation and the automatic endpoint', async () => {
    askQa.mockResolvedValueOnce({ text: 'EOC 回答', collection: 'eoc', sources: [] })
        .mockResolvedValueOnce({ text: 'EMIC 回答', collection: 'emic', sources: [] });
    const { result } = renderHook(() => useQaChat());
    act(() => result.current.setInput('Agent B'));
    await act(async () => result.current.ask());
    act(() => result.current.setInput('EMIC 登入'));
    await act(async () => result.current.ask());
    expect(askQa).toHaveBeenNthCalledWith(1, 'Agent B', 'auto');
    expect(askQa).toHaveBeenNthCalledWith(2, 'EMIC 登入', 'auto');
    expect(result.current.messages.filter(m => m.collection).map(m => m.collection)).toEqual(['eoc', 'emic']);
});
test('same page numbers retain different document names', () => {
    expect(formatSourceChip({ slide: 1, document_title: 'EOC' }).label)
        .not.toEqual(formatSourceChip({ slide: 1, document_title: 'EMIC' }).label);
});
