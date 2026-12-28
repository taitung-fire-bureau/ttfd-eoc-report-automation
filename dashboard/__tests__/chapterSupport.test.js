import { render, screen, fireEvent } from '@testing-library/react';
import ChapterSupport from '../components/ChapterSupport';

test('derived inputs are searchable and remain separate from approval and raw quotes', () => {
  render(<ChapterSupport audit={{ chapters: [{ title: '災害基本資料', counts: { derived_text: 1 }, items: [{
    line: 4, text: '甲鄉甲站', label: '保存資料與明示推導一致', status: 'derived_text',
    context: { basis: '保存站名與整列吻合', limitation: '不代表現況已查證或已核准。', inputs: [{
      evidence_id: 'E1', source_record_id: 'S1', source_system: 'CWA_API', values: { station_name: '甲站', rainfall_24hr: 0 },
    }] },
  }] }] }} />);
  fireEvent.change(screen.getByRole('textbox'), { target: { value: 'S1' } });
  expect(screen.getByText('甲鄉甲站')).toBeTruthy();
  expect(screen.getByText('查看編排或推導依據')).toBeTruthy();
  expect(screen.getByText('不代表現況已查證或已核准。')).toBeTruthy();
  expect(screen.getByText(/rainfall_24hr：0/)).toBeTruthy();
});

test('keeps audit collapsed, distinguishes text alignment and supports search', () => {
  const audit = { limitation: '不是逐句語意驗證', chapters: [{ title: '災情簡要', counts: { unmatched: 1 }, items: [
    { line: 5, text: '河川資料', status: 'unmatched', label: '尚未找到文字對照', matches: [] },
  ] }] };
  const { container } = render(<ChapterSupport audit={audit} />);
  expect(container.querySelector('details').open).toBe(false);
  fireEvent.click(screen.getByText(/逐章來源文字對照/));
  expect(screen.getByText('不是逐句語意驗證')).toBeTruthy();
  fireEvent.change(screen.getByRole('textbox'), { target: { value: '不存在' } });
  expect(screen.queryByText('河川資料')).toBeNull();
  fireEvent.change(screen.getByRole('textbox'), { target: { value: '河川' } });
  expect(screen.getByText('河川資料')).toBeTruthy();
});

test('shows structured field provenance without calling it approval', () => {
  render(<ChapterSupport audit={{ chapters: [{ title: '災害基本資料', counts: { structured_text: 1 }, items: [{
    line: 10, column: 5, text: '已完成搶修。', status: 'structured_text', label: '文字與保存的來源欄位一致',
    structured_source: { field_label: '說明', source_record_id: 'water#1', source_field: 'water.remark', source_system: 'DB', quote: '已完成搶修。' },
  }] }] }} />);
  fireEvent.click(screen.getByText(/逐章來源文字對照/));
  fireEvent.change(screen.getByRole('textbox'), { target: { value: 'water#1' } });
  expect(screen.getByText('查看來源欄位：說明')).toBeTruthy();
  expect(screen.getByText(/不代表已向來源單位查證或已核准/)).toBeTruthy();
});

test('narrative alignment shows original quote and transformation explanation', () => {
  render(<ChapterSupport audit={{ chapters: [{ title: '重點處置作為', counts: { narrative_match: 1 }, items: [{
    line: 12, text: '觀光發展處：臺東航線停駛。', status: 'narrative_match', label: '敘述與來源全文一致（仍須查證）',
    matches: [{ department: '觀光發展處', evidence_id: 'E1', quote: '台東航線停駛。', match_note: '僅比對呈現轉換，原文保留。' }],
  }] }] }} />);
  fireEvent.click(screen.getByText(/逐章來源文字對照/));
  fireEvent.change(screen.getByRole('textbox'), { target: { value: 'E1' } });
  expect(screen.getByText('台東航線停駛。')).toBeTruthy();
  expect(screen.getByText('僅比對呈現轉換，原文保留。')).toBeTruthy();
  expect(screen.getByText(/敘述與來源全文一致（仍須查證）/)).toBeTruthy();
});
