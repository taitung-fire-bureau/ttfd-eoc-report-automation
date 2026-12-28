import { requiresOverrideReason } from './gateVerdict';

export function approvalBlockers(result, notes, decision, sending) {
  const reasons = [];
  if (sending) reasons.push('正在送出審核，請稍候。');
  if (decision) reasons.push('本次審核已送出並結束。若需變更決策，請重新產報建立新的審核。');
  if (result?.publicationAllowed !== true) reasons.push('自動數值檢核尚未通過，請先排除數值來源或公式問題。填寫說明無法解除此限制。');
  const text = String(notes || '').trim();
  const stale = result?.formatGate?.violations?.some(v => v.requires_confirmation);
  if (stale && !(text.startsWith('已查證') && text.length > 3)) reasons.push('尚缺時效查證說明：完成查證後，請使用上方快速填寫區，或以「已查證」開頭填寫查證方式與結果。');
  if (result?.revisionVersion && !text.includes('已確認文字修訂未變更事實')) reasons.push('請比對修訂差異後，在說明加入「已確認文字修訂未變更事實」。');
  if (requiresOverrideReason(result?.scorecard, 'approved', 'human_review') && !text) reasons.push('AI 品質評分未通過或未執行，請填寫人工檢視後仍同意核准的理由。');
  return reasons;
}
