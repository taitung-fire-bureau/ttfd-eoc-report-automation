import { fireEvent, render, screen, within, waitFor } from '@testing-library/react';
import PipelineHomeTemplate from '../components/PipelineHomeTemplate';
import RewriteHistoryPanel from '../components/RewriteHistoryPanel';
jest.mock('../components/ReviewEvidenceHistory', () => () => <div>已保存歷程</div>);
// Network-backed candidates have their own API/component tests; navigation is isolated here.
jest.mock('../components/SourceReviewCandidates', () => () => null);

test('switching review sessions returns to the top without a new tab', async () => {
  const previous = Element.prototype.scrollIntoView;
  Element.prototype.scrollIntoView = jest.fn();
  try {
    const {rerender} = render(<PipelineHomeTemplate showReportModal reviewSessionId="parent" />);
    await waitFor(() => expect(document.activeElement.id).toBe('a6-page-top'));
    document.getElementById('a6-section-03').focus();
    screen.getByRole('dialog', { name: 'A6 人工審核' }).scrollTop = 900;
    rerender(<PipelineHomeTemplate showReportModal reviewSessionId="child" />);
    await waitFor(() => expect(document.activeElement.id).toBe('a6-page-top'));
    expect(screen.getByRole('dialog', { name: 'A6 人工審核' }).scrollTop).toBe(0);
    expect(Element.prototype.scrollIntoView).toHaveBeenLastCalledWith({block:'start',behavior:'instant'});
  } finally { Element.prototype.scrollIntoView = previous; }
});

test('header return and close share a compact action group and styling', () => {
  render(<PipelineHomeTemplate showReportModal onReturnToParentReview={jest.fn()} />);
  const group=screen.getByRole('group',{name:'審核視窗操作'});
  const buttons=within(group).getAllByRole('button');
  expect(buttons).toHaveLength(2);
  buttons.forEach(button=>expect(button.className).toContain('a6-close-btn'));
});

test('header review action opens only the existing collected report', () => {
  const open = jest.fn();
  const { rerender } = render(<PipelineHomeTemplate setShowReportModal={open} />);
  expect(screen.queryByRole('button', { name: '開啟 A6 人工審核' })).toBeNull();
  rerender(<PipelineHomeTemplate pipelineResult={{ humanReviewRequired:true }} setShowReportModal={open} />);
  fireEvent.click(screen.getAllByRole('button', { name: '開啟 A6 人工審核' })[0]);
  expect(open).toHaveBeenCalledWith(true);
});

test('overview numbers navigate to the matching section in their own document', () => {
  const scroll = jest.fn();
  const saved = Element.prototype.scrollIntoView;
  Element.prototype.scrollIntoView = scroll;
  render(<PipelineHomeTemplate showReportModal pipelineResult={{ publicationAllowed:true }} />);
  const nav = screen.getByRole('navigation', { name:'人工審核段落導覽' });
  fireEvent.click(within(nav).getByRole('button', { name:/02 查證與修訂/ }));
  expect(scroll).toHaveBeenCalledWith({block:'start',behavior:'smooth'});
  expect(document.activeElement.id).toBe('a6-section-02');
  fireEvent.click(within(screen.getByRole('region', {name:'查證與修訂'})).getByRole('button', {name:'跳至頁首'}));
  expect(document.activeElement.id).toBe('a6-page-top');
  fireEvent.click(within(screen.getByRole('region', {name:'查證與修訂'})).getByRole('button', {name:'跳至頁尾'}));
  expect(document.activeElement.id).toBe('a6-page-bottom');
  expect(scroll).toHaveBeenLastCalledWith({block:'end',behavior:'smooth'});
  Element.prototype.scrollIntoView = saved;
});

test('rewrite results expose retained candidate and score without approval claims', () => {
  render(<RewriteHistoryPanel history={{max_attempts:2, accepted_count:0, reason:'事實一致性未通過',
    attempts:[{round:1, accepted:false, before:'原稿', after:'候選', score_before:{overall_weighted_score:.8}}]}} />);
  expect(screen.getByText('第 1 次：未採用，保留前版')).toBeTruthy();
  expect(screen.getByText('分數：0.8 → 未重新評分')).toBeTruthy();
});
