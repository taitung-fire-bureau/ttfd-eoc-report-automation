import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import TextRevisionPanel from '../components/TextRevisionPanel';
jest.mock('../lib/reportMarkdown', () => ({ renderReportHtml: text => text }));

test('blocked latest validation explains missing button without opening history or reusing old pass', async () => {
  const oldFetch=global.fetch;
  global.fetch=jest.fn().mockResolvedValue({ok:true,json:async()=>({success:true,content:'saved',canEdit:true,
    revisions:[{id:'v2',version:2,actor:{},evidenceIds:[],validations:[
      {id:'old',status:'ready_for_review',sessionId:'old-child'},
      {id:'new',status:'blocked',reasons:['修訂語意無法確認一致，請比對修改內容。']}
    ]}]})});
  try {
    render(<TextRevisionPanel sessionId="parent" onValidatedRevision={jest.fn()} />);
    expect(await screen.findByText('第 2 版修訂尚未取得可開啟的審核卷宗')).toBeTruthy();
    expect(screen.getByRole('status').textContent).toContain('修訂語意無法確認一致');
    expect(screen.queryByRole('button',{name:'開啟修訂版進行人工審核'})).toBeNull();
    expect(global.fetch).toHaveBeenCalledTimes(1);
  } finally {global.fetch=oldFetch;}
});
test('saved validation remains openable after remount', async () => {
  const oldFetch = global.fetch;
  const child = { id: 'child-saved', runId: 'REV-saved' };
  const revision = { id: 'v1', version: 1, actor: {}, evidenceIds: [], validations: [
    { id: 'REV-saved', runId: 'REV-saved', status: 'ready_for_review', sessionId: child.id }
  ] };
  const open = jest.fn();
  global.fetch = jest.fn()
    .mockResolvedValueOnce({ ok: true, json: async () => ({ success: true, content: 'saved', canEdit: true, revisions: [revision] }) })
    .mockResolvedValueOnce({ ok: true, json: async () => ({ success: true, session: child }) });
  try {
    render(<TextRevisionPanel sessionId="parent" onValidatedRevision={open} />);
    fireEvent.click(await screen.findByText('已保存的修訂提案（1 版）'));
    expect(screen.getByRole('button', { name: '開啟修訂版進行人工審核' })).toBeTruthy();
    fireEvent.click(screen.getByText(/修訂提案 V1 ·/));
    expect(screen.getByText('修訂產報：REV-saved')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '開啟第 1 版修訂 的人工審核與逐章建議' }));
    await waitFor(() => expect(open).toHaveBeenCalledWith(child));
    expect(global.fetch.mock.calls[1][0]).toBe('/api/hitl/sessions?id=child-saved');
  } finally { global.fetch = oldFetch; }
});

test('child review retains origin proposal and compares it before any new validation', async () => {
  const oldFetch = global.fetch;
  global.fetch = jest.fn().mockResolvedValue({ok:true,json:async()=>({success:true,
    content:'修訂內容', revisions:[], canEdit:true, originRevision:{id:'v1',version:1,
      before:'原始內容',content:'修訂內容',actor:{displayName:'系統管理員'},evidenceIds:[],validations:[]}})});
  try {
    render(<TextRevisionPanel sessionId="child" originalContent="修訂內容" />);
    expect(screen.getByText('已保存的修訂提案（讀取中…）')).toBeTruthy();
    await screen.findByText('已保存的修訂提案（1 版）');
    fireEvent.click(screen.getByRole('button', {name:'與原稿比較'}));
    expect(screen.getAllByText('差異：修訂內容').length).toBeGreaterThan(0);
    expect(screen.getByText('系統管理員').className).toContain('actor-chip');
    expect(global.fetch).toHaveBeenCalledTimes(1);
  } finally { global.fetch=oldFetch; }
});
jest.mock('../components/ReportDiffView', () => function Diff({ after }) { return <div>差異：{after}</div>; });

test('revalidation result opens its own review session only on explicit action', async () => {
  const oldFetch = global.fetch;
  const revision = { id: 'v1', version: 1, actor: {}, evidenceIds: [], createdAt: '2026-09-19', content: '修訂內容' };
  const child = { id: 'child', runId: 'REV-1' };
  const open = jest.fn();
  global.fetch = jest.fn()
    .mockResolvedValueOnce({ ok: true, json: async () => ({ success: true, content: revision.content, canEdit: true, revisions: [revision] }) })
    .mockResolvedValueOnce({ ok: true, json: async () => ({ success: true, session: child, revision, result: {} }) });
  try {
    render(<TextRevisionPanel sessionId="s1" originalContent="原稿" onValidatedRevision={open} />);
    fireEvent.click(await screen.findByRole('button', { name: '重新檢核最新修訂' }));
    const button = await screen.findByRole('button', { name: '開啟修訂版進行人工審核' });
    expect(open).not.toHaveBeenCalled();
    fireEvent.click(button); expect(open).toHaveBeenCalledWith(child);
  } finally { global.fetch = oldFetch; }
});

test('one document view at a time; switching preview and editing retains unsaved changes', async () => {
  const oldFetch = global.fetch;
  global.fetch = jest.fn().mockResolvedValue({ ok: true, json: async () => ({ success: true, content: '原始內容', canEdit: true, revisions: [], baseHash: 'hash' }) });
  try {
    render(<TextRevisionPanel sessionId="s1" originalContent="原始內容" />);
    await waitFor(() => expect(screen.getByRole('button', { name: '編輯修訂提案' })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: '編輯修訂提案' }));
    fireEvent.change(screen.getByLabelText('修訂內容'), { target: { value: '新的文字' } });
    fireEvent.click(screen.getByRole('button', { name: '修訂預覽（未儲存）' }));
    expect(screen.getByLabelText('修訂提案預覽').textContent).toBe('新的文字');
    expect(screen.queryByLabelText('原始草稿內容')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '編輯修訂提案' }));
    expect(screen.getByLabelText('修訂內容').value).toBe('新的文字');
    fireEvent.click(screen.getByRole('button', { name: '原始草稿' }));
    expect(screen.getByLabelText('原始草稿內容').textContent).toBe('原始內容');
    expect(screen.queryByLabelText('修訂提案預覽')).toBeNull();
  } finally { global.fetch = oldFetch; }
});

test('successful save updates version count without refetch and shows a receipt', async () => {
  const oldFetch = global.fetch;
  Element.prototype.scrollIntoView = jest.fn();
  global.fetch = jest.fn()
    .mockResolvedValueOnce({ ok: true, json: async () => ({ success: true, content: '原始內容', canEdit: true, revisions: [], baseHash: 'hash' }) })
    .mockResolvedValueOnce({ ok: true, json: async () => ({ success: true, revision: { id: 'v1', version: 1, content: '新內容', before: '原始內容', contentHash: 'new-hash', reason: '語句調整', evidenceIds: [], actor: { username: 'editor' }, createdAt: '2026-09-19T00:00:00Z' } }) });
  try {
    render(<TextRevisionPanel sessionId="s1" originalContent="原始內容" />);
    fireEvent.click(await screen.findByRole('button', { name: '編輯修訂提案' }));
    fireEvent.change(screen.getByLabelText('修訂內容'), { target: { value: '新內容' } });
    fireEvent.change(screen.getByLabelText('本次文字修改說明（必填）'), { target: { value: '語句調整' } });
    fireEvent.click(screen.getByRole('button', { name: '保存提案（待重新檢核）' }));
    expect(await screen.findByText('已保存的修訂提案（1 版）')).toBeTruthy();
    expect(screen.getByRole('status').textContent).toContain('已保存修訂提案 V1');
    expect(global.fetch).toHaveBeenCalledTimes(2);
  } finally { global.fetch = oldFetch; }
});

test('rejected save displays server reason next to action and keeps unsaved content', async () => {
  const oldFetch = global.fetch;
  Element.prototype.scrollIntoView = jest.fn();
  global.fetch = jest.fn()
    .mockResolvedValueOnce({ ok: true, json: async () => ({ success: true, content: '3 件', canEdit: true, revisions: [], baseHash: 'hash' }) })
    .mockResolvedValueOnce({ ok: false, json: async () => ({ success: false, errorType: 'business', errorCode: 'VALIDATION_ERROR', error: '數字內容有變更，請回來源訂正後重新產報。' }) });
  try {
    render(<TextRevisionPanel sessionId="s1" originalContent="3 件" />);
    fireEvent.click(await screen.findByRole('button', { name: '編輯修訂提案' }));
    fireEvent.change(screen.getByLabelText('修訂內容'), { target: { value: '4 件' } });
    fireEvent.change(screen.getByLabelText('本次文字修改說明（必填）'), { target: { value: '調整' } });
    fireEvent.click(screen.getByRole('button', { name: '保存提案（待重新檢核）' }));
    expect((await screen.findByRole('alert')).textContent).toContain('數字內容有變更');
    expect(screen.getByLabelText('修訂內容').value).toBe('4 件');
    expect(screen.getByText('已保存的修訂提案（0 版）')).toBeTruthy();
  } finally { global.fetch = oldFetch; }
});
