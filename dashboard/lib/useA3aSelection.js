import { useCallback, useEffect, useRef, useState } from 'react';
import { NETWORK_ERROR_MESSAGE, serverErrorMessage } from './userMessages';

const ID_PATTERN = /^A3A-[a-f0-9]{64}$/;
export const a3aSelectionKey = (userId, event) => `ttfd:quick-report:a3a:${JSON.stringify([userId, event])}`;

// Remember only an explicitly selected version ID, never source data or credentials.
// The server validates the file, event binding and time again before each report.
export default function useA3aSelection({ event, user, allowed }) {
  const userId = user?.id || user?.username || '';
  const scope = JSON.stringify([userId, event, Boolean(allowed)]);
  const key = allowed && userId && event ? a3aSelectionKey(userId, event) : null;
  const [state, setState] = useState({ scope: null, record: null, loading: false, error: '', note: '' });
  const pending = useRef(null);

  useEffect(() => {
    const controller = new AbortController();
    pending.current = controller;
    const initial = { scope, record: null, loading: false, error: '', note: '' };
    let saved;
    try { saved = key ? localStorage.getItem(key) : null; }
    catch { setState({ ...initial, note: '瀏覽器無法保存選擇，重新整理後需再次選用 A3a。' }); return () => controller.abort(); }
    if (!saved) {
      setState(initial);
      return () => controller.abort();
    }
    if (!ID_PATTERN.test(saved)) {
      setState({ ...initial, error: '先前的 A3a 選擇無法辨識，請重新選用版本或取消引用。' });
      return () => controller.abort();
    }
    setState({ ...initial, loading: true });
    async function restore() {
      try {
        const response = await fetch('/api/emic-a3a-import', {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, signal: controller.signal,
          body: JSON.stringify({ operation: 'list', targetEvent: event }),
        });
        const result = await response.json();
        if (!response.ok || !result.ok) {
          if (!controller.signal.aborted) setState({ ...initial, error: serverErrorMessage(result, '無法讀取已保存的 A3a 版本。') });
          return;
        }
        const record = result.records?.find(item => item.import_id === saved && item.target_event === event);
        if (!record) {
          if (!controller.signal.aborted) setState({ ...initial, error: '先前選用的 A3a 版本目前不可用，請重新選用版本或取消引用。' });
          return;
        }
        if (!controller.signal.aborted) setState({ ...initial, record, note: '已恢復此帳號在本瀏覽器為此事件選用的版本；來源資料未自動更新。' });
      } catch (failure) {
        if (!controller.signal.aborted) setState({ ...initial, error: NETWORK_ERROR_MESSAGE });
      }
    }
    restore();
    return () => controller.abort();
  }, [event, key, scope]);

  const select = useCallback(record => {
    if (record && (record.target_event !== event || !ID_PATTERN.test(record.import_id))) return;
    pending.current?.abort();
    let note = '';
    try {
      if (key) {
        if (record) localStorage.setItem(key, record.import_id);
        else localStorage.removeItem(key);
      }
    } catch { note = '瀏覽器無法保存選擇，重新整理後需再次選用 A3a。'; }
    setState({ scope, record, loading: false, error: '', note });
  }, [event, key, scope]);

  const current = state.scope === scope ? state : { record: null, loading: true, error: '', note: '' };
  return { selection: current.record, loading: current.loading, error: current.error, note: current.note, select };
}
