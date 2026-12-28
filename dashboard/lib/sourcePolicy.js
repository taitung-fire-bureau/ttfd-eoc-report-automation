/** 前後端共用來源政策；資料只定義於相鄰的 sourcePolicyRegistry.json。 */
import registry from './sourcePolicyRegistry.json';

export const SOURCE_POLICY = Object.freeze(registry.items || {});

export function policyFor(item) {
    const candidates = SOURCE_POLICY[item];
    if (!Array.isArray(candidates)) throw new Error(`未登記的資料項來源政策：${item}`);
    return candidates;
}

export function primaryOf(item) {
    const candidates = policyFor(item);
    return candidates.find((candidate) => candidate.source_mode === 'primary') || candidates[0];
}

export function fallbacksOf(item) {
    return policyFor(item).filter((candidate) => candidate.source_mode === 'fallback');
}

export function candidateFor(item, { sourceSystem = null, runtimeId = null } = {}) {
    return policyFor(item).find((candidate) => (
        (sourceSystem && candidate.source_system === sourceSystem)
        || (runtimeId && candidate.runtime_id === runtimeId)
    )) || null;
}

export function policyRank(item, runtimeId) {
    const index = policyFor(item).findIndex((candidate) => candidate.runtime_id === runtimeId);
    return index < 0 ? Number.POSITIVE_INFINITY : index;
}

export function isSourceDown(status) {
    if (typeof status === 'boolean') return !status;
    if (typeof status === 'number') return status >= 400;
    if (typeof status === 'string') {
        return (registry.source_down_statuses || []).includes(status.trim().toLowerCase());
    }
    if (status && typeof status === 'object') {
        if (Object.prototype.hasOwnProperty.call(status, 'ok')) return !Boolean(status.ok);
        if (Object.prototype.hasOwnProperty.call(status, 'status')) return isSourceDown(status.status);
    }
    return false;
}
