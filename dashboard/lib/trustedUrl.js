// 遠端連線須 HTTPS；HTTP 僅留給明確的 loopback 主機。
export function trustedServiceUrl(raw) {
    const parsed = new URL(raw);
    const loopback = ['127.0.0.1', 'localhost', '[::1]', '::1'].includes(parsed.hostname);
    if (parsed.username || parsed.password
        || !(parsed.protocol === 'https:' || (parsed.protocol === 'http:' && loopback))) {
        throw new Error('服務網址必須使用 HTTPS，HTTP 僅允許 127.0.0.1、localhost 或 ::1');
    }
    return parsed;
}
