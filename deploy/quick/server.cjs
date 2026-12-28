'use strict';
const fs = require('node:fs');
const https = require('node:https');
const path = require('node:path');
const { parse } = require('node:url');
// 對內服務也只走 HTTPS：主機 nginx 以 HTTPS 連進來並驗證這張憑證（見 nginx.conf）。
// 憑證由 install-release.sh 產生，compose.yaml 以唯讀方式掛載到這個固定位置。
const TLS_DIR = '/app/tls';
const routes = Object.freeze({
  '/': ['GET', 'HEAD'], '/login': ['GET', 'HEAD'],
  '/api/health': ['GET'], '/api/auth/me': ['GET'],
  '/api/auth/login': ['POST'], '/api/auth/logout': ['POST'],
  '/api/board/events': ['GET'], '/api/board/seqs': ['GET'],
  '/api/board/download': ['GET'], '/api/emic-a3a-import': ['POST'],
  '/api/report-layout-preview': ['POST'], '/api/report-draft-docx': ['POST'],
  '/api/report-open-cases': ['POST'],
});
function allowedPath(rawUrl, method) {
  const raw = rawUrl.split('?')[0];
  if (!raw.startsWith('/') || /[%\\]/.test(raw) || raw.includes('//') || /(^|\/)\.{1,2}(\/|$)/.test(raw)) return false;
  if (raw.startsWith('/_next/static/')) return ['GET', 'HEAD'].includes(method);
  return Boolean(routes[raw]?.includes(method));
}
module.exports = { allowedPath, routes };
if (require.main === module) {
  if (!process.env.JWT_SECRET || process.env.JWT_SECRET.length < 32) throw new Error('JWT_SECRET must contain at least 32 characters');
  const next = require('next');
  const app = next({ dev: false });
  const handle = app.getRequestHandler();
  const loginAttempts = new Map();
  let activeReports = 0;
  const heavy = new Set(['/api/report-layout-preview', '/api/report-draft-docx', '/api/report-open-cases']);
  const tlsOptions = {
    key: fs.readFileSync(path.join(TLS_DIR, 'upstream.key')),
    cert: fs.readFileSync(path.join(TLS_DIR, 'upstream.crt')),
    minVersion: 'TLSv1.2',
  };
  app.prepare().then(() => {
    const server = https.createServer(tlsOptions, async (req, res) => {
      const pathname = req.url.split('?')[0];
      res.setHeader('X-Content-Type-Options', 'nosniff');
      res.setHeader('Referrer-Policy', 'no-referrer');
      res.setHeader('X-Frame-Options', 'DENY');
      if (!pathname.startsWith('/_next/static/')) res.setHeader('Cache-Control', 'private, no-store');
      const reject = (status, message) => { res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8' }); res.end(JSON.stringify({ ok: false, errorType: 'business', errorCode: 'REQUEST_REJECTED', error: message })); };
      if (!allowedPath(req.url, req.method)) return reject(404, '本入口未開放此功能。');
      // Ignore Next middleware bypass hints even though the gate is outside Next.
      delete req.headers['x-middleware-subrequest'];
      if (req.method === 'POST' && req.headers.origin && req.headers.origin !== process.env.PUBLIC_ORIGIN) return reject(403, '來源不符。');
      if (pathname === '/api/auth/login') {
        const now = Date.now();
        for (const [key, entry] of loginAttempts) if (entry.until < now) loginAttempts.delete(key);
        const key = req.headers['x-real-ip'] || req.socket.remoteAddress;
        const entry = loginAttempts.get(key) || { count: 0, until: now + 600000 };
        if (++entry.count > 30) { res.setHeader('Retry-After', '600'); return reject(429, '登入嘗試過多，請稍後再試。'); }
        loginAttempts.set(key, entry);
      }
      if (process.env.COOKIE_SECURE !== 'false') {
        const original = res.setHeader.bind(res);
        res.setHeader = (name, value) => original(name, name.toLowerCase() === 'set-cookie'
          ? (Array.isArray(value) ? value.map(v => v + '; Secure') : value + '; Secure') : value);
      }
      if (heavy.has(pathname)) {
        if (activeReports >= 3) { res.setHeader('Retry-After', '10'); return reject(429, '目前有三份報告處理中，請稍後重試。'); }
        activeReports += 1;
        let released = false;
        const release = () => { if (!released) { activeReports -= 1; released = true; } };
        res.once('finish', release); res.once('close', release);
      }
      try { await handle(req, res, parse(req.url, true)); }
      catch (error) { console.error('Quick server request failed', error); if (!res.headersSent) reject(500, '處理失敗，請稍後重試。'); else res.end(); }
    });
    server.requestTimeout = 180000;
    server.headersTimeout = 15000;
    server.listen(Number(process.env.PORT || 3000), process.env.HOST || '0.0.0.0', () => console.log('Quick-report server ready'));
  });
}
