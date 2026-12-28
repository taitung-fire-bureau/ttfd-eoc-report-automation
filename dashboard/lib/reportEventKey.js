// lib/reportEventKey.js — 產報時「事件身分」與「前端快照鍵」的分野
//
// ## 為什麼要拆成兩支
//
// 原本首頁只有一支 `getReportEventKey() = boardEvent || activeSource || 'default'`，
// 同時餵給兩個用途完全不同的地方：
//
//   ① `/api/report-state` 的前端快照鍵——只是瀏覽器端暫存，用來源分桶無妨
//   ② 送進 `run_pipeline` 的 `eventName`——這是**跨報比對的事件身分**
//
// ②拿 `activeSource` 當 fallback 是實質錯誤：沒選看板事件時，所有正式產報的
// 事件名都會是字串 `"real"`。於是兩個**不同災害**在帳本裡是同一個 event_key，
// 第二報會拿第一報當 N-1 基準，產出根本不該存在的累計倒退／時間倒流。
// 而且 `"real"` 是非空字串，`cross_report_checks` 新加的「認不出事件就不比」
// 守門完全攔不到它——它看起來就像一個合法的事件名。
//
// （外部程式審查 2026-09-16 H-02 實測重現：兩個不同災害都未選 boardEvent，
//   各送 `real`，X1 產生 E009、全欄位引擎產生 NV-X001。）
//
// ## 已知的另一半（尚未處理）
//
// `eventName` 回 null 之後，`numeric_validation.normalize_event_key(None)` 仍會
// 得到共用的 `"unknown-event"`，全欄位 N-1 引擎依舊可能跨事件借基準。
// 那一半要在後端統一事件身分解析時一起處理。本檔只保證：
// **不再拿來源模式冒充事件名**。

/** 來源模式，不是事件名稱。 */
const SOURCE_MODES = new Set(['real', 'mock', 'default']);

/**
 * 送進產報流程的事件身分。
 *
 * 取不到可信的事件名就回 `null`——讓後端明確落成「認不出事件，不做跨報比對」，
 * 而不是用一個看起來合法的假名字安靜地把兩個災害混在一起。
 *
 * @param {string|null|undefined} boardEvent 承辦人在看板選的事件
 * @returns {string|null}
 */
export function resolveReportEventName(boardEvent) {
    const name = typeof boardEvent === 'string' ? boardEvent.trim() : '';
    if (!name) return null;
    // 防手滑：真的有人把事件命名成 real／mock 時，它也不該當事件身分用。
    if (SOURCE_MODES.has(name.toLowerCase())) return null;
    return name;
}

/**
 * `/api/report-state` 的前端快照鍵。
 *
 * 這裡**保留**以來源分桶的行為：它只是瀏覽器端的暫存分類，
 * 不參與任何跨報比對，也不會進報告帳本。
 */
export function resolveReportStateKey(boardEvent, activeSource) {
    return resolveReportEventName(boardEvent) || activeSource || 'default';
}
