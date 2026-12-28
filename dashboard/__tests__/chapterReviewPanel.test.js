import { render, screen, fireEvent, within } from '@testing-library/react';
import ChapterReviewPanel from '../components/ChapterReviewPanel';

test('shows old or unavailable result honestly', () => {
  const { rerender } = render(<ChapterReviewPanel />);
  expect(screen.getByText(/尚無逐章建議/)).toBeInTheDocument();
  rerender(<ChapterReviewPanel review={{ status: 'unavailable', reason: '漏列章節' }} />);
  expect(screen.getByRole('status')).toHaveTextContent('漏列章節');
});

test('chapter expands to numbered quote and improvement', () => {
  render(<ChapterReviewPanel review={{status:'completed',model:'test',elapsed_seconds:1,chapters:[{
    id:'C1',title:'重點處置作為',score:0.8,findings:[{line:12,quote:'鏟裝車20台',reason:'段落太長',suggestion:'分項呈現'}]
  }]}} />);
  const outer = screen.getByText(/查看 1 章評分與建議明細/).closest('details');
  const chapter = screen.getByText(/表達清楚度 0.80/).closest('details');
  expect(outer).not.toHaveAttribute('open');
  expect(chapter).not.toHaveAttribute('open');
  const overview = screen.getByLabelText('章節審查摘要');
  expect(overview).toHaveTextContent('1 章有改善建議，共 1 項');
  expect(overview).toHaveTextContent('建議：分項呈現');
  fireEvent.click(screen.getByRole('button', { name: '查看「重點處置作為」修改建議' }));
  expect(outer).toHaveAttribute('open');
  expect(chapter).toHaveAttribute('open');
  expect(within(chapter).getByText('鏟裝車20台')).toBeInTheDocument();
  expect(within(chapter).getByText('段落太長')).toBeInTheDocument();
  expect(within(chapter).getByRole('listitem')).toBeInTheDocument();
  expect(screen.getByText(/不會自動修改或核准/)).toBeInTheDocument();
});

test('summary separates chapters from findings and resets when report changes', () => {
  const review = {status:'completed',model:'gemma4:12b',chapters:[
    {id:'C1',title:'災情簡要',score:1,findings:[]},
    {id:'C2',title:'應變作為',score:0.5,findings:[
      {line:2,quote:'甲',reason:'互斥',suggestion:'查證'},
      {line:3,quote:'乙',reason:'重複',suggestion:'合併呈現'},
    ]},
  ]};
  const {rerender} = render(<ChapterReviewPanel review={review} />);
  expect(screen.getByLabelText('章節審查摘要')).toHaveTextContent('1 章有改善建議，共 2 項；其餘 1 章未提出建議');
  fireEvent.click(screen.getByRole('button', {name:'查看「應變作為」修改建議'}));
  expect(screen.getByText(/查看 2 章評分與建議明細/).closest('details')).toHaveAttribute('open');
  rerender(<ChapterReviewPanel review={{...review,chapters:review.chapters.map(c=>({...c,score:1,findings:[]}))}} />);
  expect(screen.getByText(/查看 2 章評分與建議明細/).closest('details')).not.toHaveAttribute('open');
  expect(screen.getByLabelText('章節審查摘要')).toHaveTextContent('本次 2 章均未提出具體改善建議；仍請人工確認內容');
  expect(screen.queryByRole('button', {name:/修改建議/})).not.toBeInTheDocument();
});
