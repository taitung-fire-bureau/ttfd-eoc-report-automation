import {render} from '@testing-library/react';
import ReportDiffView from '../components/ReportDiffView';

test('added blank lines and removed text carry colors without copied style sheets', () => {
  const {container}=render(<ReportDiffView before={'標題\n舊文字\n結尾'} after={'標題\n\n結尾'} />);
  const added=container.querySelector('.diff-line.added');
  const removed=container.querySelector('.diff-line.removed');
  expect(added.style.backgroundColor).toBe('rgba(34, 197, 94, 0.14)');
  expect(added.style.minHeight).toBe('1.55em');
  expect(removed.style.backgroundColor).toBe('rgba(239, 68, 68, 0.14)');
  expect(removed.querySelector('.diff-text').style.color).toBe('inherit');
});
