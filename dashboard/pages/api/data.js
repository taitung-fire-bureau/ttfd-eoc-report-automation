import { publicMessage } from '../../lib/publicErrors';
import { withApiErrors, internalError, backendError, publicResponse } from '../../lib/apiErrors';
import https from 'node:https';
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import tls from 'node:tls';
import { trustedServiceUrl } from '../../lib/trustedUrl';

import { createLogger } from '../../lib/logger';
import { mergeDisasters } from '../../lib/a2Merge';
import { spawnPythonScriptAsync } from '../../lib/pythonRunner';
import {
    candidateFor,
    isSourceDown,
    policyRank,
    primaryOf,
} from '../../lib/sourcePolicy';

const log = createLogger('api/data');

// 正式網址寫在這裡，`CWA_BASE_URL` 只在**明確設值**時覆寫（給失敗情境 E2E 指向
// 本機假上游用）。未設或設成空字串一律走正式網址——絕不能因為少設一個變數就
// 靜靜地不去打真的來源。
const CWA_BASE_URL =
    (process.env.CWA_BASE_URL || '').trim() ||
    'https://opendata.cwa.gov.tw/api/v1/rest/datastore';
const DEFAULT_TTFD_URL = 'https://emic.ttfd.gov.tw/dspost/public/';
const TARGET_COUNTY = '臺東縣';
const SYSTEM_LABEL = '系統';
const TTFD_TIMEOUT_MS = 15000;

let warnedInsecure = false;
let warnedCwaInsecure = false;

function getTtfdUrl() {
    return process.env.TTFD_BOARD_URL || DEFAULT_TTFD_URL;
}

function isSslVerifyEnabled() {
    const raw = process.env.TTFD_SSL_VERIFY;
    if (raw === undefined) return true;
    return raw.toLowerCase() !== 'false';
}

function isCwaSslVerifyEnabled() {
    const raw = process.env.CWA_SSL_VERIFY;
    if (raw === undefined) return true;
    return raw.toLowerCase() !== 'false';
}

function httpsGetJson(url, sslVerify) {
    return new Promise((resolve, reject) => {
        const parsed = new URL(url);
        const options = {
            method: 'GET',
            hostname: parsed.hostname,
            port: parsed.port || 443,
            path: parsed.pathname + parsed.search,
            headers: { Accept: 'application/json' },
            timeout: TTFD_TIMEOUT_MS,
            rejectUnauthorized: sslVerify,
        };
        const req = https.request(options, (res) => {
            let data = '';
            res.setEncoding('utf-8');
            res.on('data', (chunk) => { data += chunk; });
            res.on('end', () => {
                if (res.statusCode >= 200 && res.statusCode < 300) {
                    try {
                        resolve(JSON.parse(data));
                    } catch (e) {
                        reject(new Error(`JSON parse failed: ${e.message}`));
                    }
                } else {
                    reject(new Error(`HTTP ${res.statusCode}: ${data.slice(0, 200)}`));
                }
            });
        });
        req.on('timeout', () => req.destroy(new Error('Request timed out')));
        req.on('error', reject);
        req.end();
    });
}

function formatValue(value) {
    const parsed = parseFloat(value);
    return Number.isNaN(parsed) || parsed < 0 ? '-' : parsed;
}

function buildSource(label, fetchedAt, extra = {}) {
    return {
        label,
        fetchedAt,
        obsTime: extra.obsTime || fetchedAt,
        ...extra,
    };
}

async function fetchCwaDataset(apiKey, datasetId) {
    const sslVerify = isCwaSslVerifyEnabled();
    if (!sslVerify && !warnedCwaInsecure) {
        log.warn('CWA_SSL_VERIFY=false — SSL verification disabled for CWA. Dev only; production must keep true.');
        warnedCwaInsecure = true;
    }
    const url = `${CWA_BASE_URL}/${datasetId}?Authorization=${apiKey}&format=JSON`;
    return httpsGetJson(url, sslVerify);
}

// DEVLOG-059：來源候選一律查 registry，不再硬寫 primaryOf——備援命中時同一支
// mapper 會被餵進 weather_fallback 還原的測站，只有 _source 這幾欄不同。
function weatherSourceMeta(item, datasetId, fetchedAt, station, options) {
    const { runtimeId = 'cwa', freshness = 'live', fallbackReason = null } = options || {};
    const candidate = candidateFor(item, { runtimeId }) || primaryOf(item);
    const extra = {
        sourceSystem: candidate.source_system,
        sourceMode: candidate.source_mode,
        sourceLocator: candidate.locator,
        freshness,
        fallbackReason,
        stationId: station.StationId,
        obsTime: station.ObsTime?.DateTime || fetchedAt,
    };
    if (runtimeId === 'cwa') extra.endpoint = `${CWA_BASE_URL}/${datasetId}`;
    return buildSource(candidate.label, fetchedAt, extra);
}

export function mapRainfallStations(payload, fetchedAt = new Date().toISOString(), options = {}) {
    return (payload?.records?.Station || [])
        .filter((station) => station.GeoInfo?.CountyName === TARGET_COUNTY)
        .map((station) => ({
            name: station.StationName,
            town: station.GeoInfo?.TownName,
            hr1: formatValue(station.RainfallElement?.Past1hr?.Precipitation),
            hr3: formatValue(station.RainfallElement?.Past3hr?.Precipitation),
            hr24: formatValue(station.RainfallElement?.Past24hr?.Precipitation),
            _source: weatherSourceMeta('rainfall', 'O-A0002-001', fetchedAt, station, options),
        }));
}

export function mapWindStations(payload, fetchedAt = new Date().toISOString(), options = {}) {
    return (payload?.records?.Station || [])
        .filter((station) => station.GeoInfo?.CountyName === TARGET_COUNTY)
        .map((station) => ({
            name: station.StationName,
            town: station.GeoInfo?.TownName,
            windSpeed: formatValue(station.WeatherElement?.WindSpeed),
            windDir: formatValue(station.WeatherElement?.WindDirection),
            gust: formatValue(station.WeatherElement?.GustInfo?.PeakGustSpeed),
            _source: weatherSourceMeta('wind', 'O-A0001-001', fetchedAt, station, options),
        }));
}

export function annotateDisasterSources(
    items,
    sourceUsed,
    fetchedAt,
    webEndpoint = getTtfdUrl(),
    sourceFallbackReason = null,
) {
    const candidate = candidateFor('disasters', { runtimeId: sourceUsed }) || primaryOf('disasters');
    const endpoint = sourceUsed === 'db'
        ? 'backend/scripts/board_query.py?action=disasters'
        : sourceUsed === 'tsv'
            ? 'backend/data/board_export/*.tsv'
            : webEndpoint;
    return (Array.isArray(items) ? items : []).map((item) => ({
        ...item,
        _source: buildSource(candidate.label, fetchedAt, {
            sourceSystem: candidate.source_system,
            sourceMode: candidate.source_mode,
            sourceLocator: endpoint,
            fallbackReason: candidate.source_mode === 'fallback'
                ? sourceFallbackReason || `依來源政策採用 ${candidate.label}`
                : null,
            obsTime: item?.timestamp || fetchedAt,
            endpoint,
        }),
    }));
}

// TTFD 主機沒送中繼憑證（chain 不完整）：curl 走 Windows 憑證庫會自動補抓所以驗得過，
// Node 不會 → UNABLE_TO_VERIFY_LEAF_SIGNATURE。專案內附 TWCA 中繼憑證補齊信任鏈
//（DEVLOG-044；治本＝網管在伺服器補中繼憑證，見 docs/technical/ttfd_ssl_policy.md）。
let ttfdCaBundle = null; // null=未載入; undefined=載入失敗(維持 Node 預設)
function getTtfdCa() {
    if (ttfdCaBundle !== null) return ttfdCaBundle;
    const candidates = [
        path.join(process.cwd(), 'certs', 'twca-intermediate.pem'),
        path.join(process.cwd(), 'dashboard', 'certs', 'twca-intermediate.pem'),
    ];
    ttfdCaBundle = undefined;
    for (const p of candidates) {
        try {
            const pem = fs.readFileSync(p, 'utf-8');
            ttfdCaBundle = [...tls.rootCertificates, pem];
            break;
        } catch (e) { /* try next */ }
    }
    if (ttfdCaBundle === undefined) {
        log.warn('TWCA intermediate cert not found — TTFD TLS may fail with incomplete chain');
    }
    return ttfdCaBundle;
}

// 氣象備援（DEVLOG-059）：Node 端沒有 sqlite driver，CWA 即時失敗時 spawn
// weather_fallback_query.py 讀歷史觀測庫。**只有失敗這條罕見路徑才 spawn**，
// 正常情況一次都不會呼叫。
export async function fetchWeatherFallback(item) {
    const scriptPath = path.join(process.cwd(), '..', 'backend', 'scripts', 'weather_fallback_query.py');
    try {
        const result = await spawnPythonScriptAsync(scriptPath, { item }, { timeoutMs: 15000 });
        if (result.timedOut) return { ok: false, error: 'weather_fallback_query 逾時（15s）' };
        if (result.error) throw result.error;
        if (result.status !== 0) {
            throw new Error(result.stderr || 'weather fallback process failed');
        }
        const json = JSON.parse(String(result.stdout || '').trim());
        if (!json.ok) return { ok: false, ...backendError(json) };
        return json;
    } catch (err) {
        if (err.code === 'PYTHON_CONFIGURATION_ERROR') throw err;
        return { ok: false, ...internalError(err) };
    }
}

// 單一氣象資料項的三態解析：即時 → 備援 → 無資料。
// 回傳形狀刻意與 a2 的 dataStatus 對齊，前端 badge 直接吃。
async function resolveWeatherItem(item, settled, fetchedAt, mapper) {
    if (settled.ok) {
        return {
            stations: mapper(settled.payload, fetchedAt),
            status: 'ok',
            freshness: 'live',
            sourceMode: 'primary',
            obsTime: null,
            error: null,
            warning: null,
        };
    }

    log.warn(`[A1] CWA ${item} 即時取數失敗，改查歷史觀測庫備援`, settled.error);
    const liveError = '[SOURCE_UNAVAILABLE] 資料來源暫時無法使用，請稍後再試。';
    const fb = await fetchWeatherFallback(item);
    const stations = (fb.ok && Array.isArray(fb.stations)) ? fb.stations : [];

    if (!stations.length) {
        // 沒有備援就是沒有——維持空陣列，絕不填推估值。
        return {
            stations: [],
            status: 'unavailable',
            freshness: 'unavailable',
            sourceMode: null,
            obsTime: null,
            error: liveError,
            fallbackReason: fb.reason || fb.error || null,
            warning: fb.warning || `中央氣象署${item}即時資料取得失敗，且無可用備援`,
        };
    }

    return {
        stations: mapper({ records: { Station: stations } }, fetchedAt, {
            runtimeId: 'weather_store',
            freshness: fb.freshness,
            fallbackReason: fb.reason || null,
        }),
        status: fb.status === 'stale' ? 'stale' : 'fallback',
        freshness: fb.freshness,
        sourceMode: 'fallback',
        obsTime: fb.observationTime || null,
        ageMinutes: fb.ageMinutes ?? null,
        maxAgeMinutes: fb.maxAgeMinutes ?? null,
        error: liveError,
        fallbackReason: fb.reason || null,
        warning: fb.warning || null,
    };
}

// 兩項都即時才算 ok；只要有一項落到備援／過期／無資料就是 degraded，
// 兩項都拿不到任何資料才是 error。避免「一半壞了畫面還全綠」。
function a1OverallStatus(rainfallResult, windResult) {
    const results = [rainfallResult, windResult];
    if (results.every((r) => r.status === 'ok')) return 'ok';
    if (results.every((r) => r.status === 'unavailable')) return 'error';
    return 'degraded';
}

function weatherStatusPayload(result) {
    return {
        status: result.status,
        freshness: result.freshness,
        sourceMode: result.sourceMode,
        obsTime: result.obsTime,
        ageMinutes: result.ageMinutes ?? null,
        maxAgeMinutes: result.maxAgeMinutes ?? null,
        fallbackReason: result.fallbackReason || null,
        error: result.error,
        warning: result.warning,
    };
}

// 看板 DB 直讀災情（A2 主資料源，DEVLOG-044）：spawn board_query.py action=disasters。
async function fetchBoardDbDisasters() {
    const scriptPath = path.join(process.cwd(), '..', 'backend', 'scripts', 'board_query.py');
    try {
        const result = await spawnPythonScriptAsync(scriptPath, { action: 'disasters' }, { timeoutMs: 30000 });
        if (result.timedOut) return { ok: false, error: 'board_query 逾時（30s）' };
        if (result.error) throw result.error;
        if (result.status !== 0) throw new Error(result.stderr || 'board query process failed');
        const json = JSON.parse(String(result.stdout || '').trim());
        if (!json.ok) return { ok: false, ...backendError(json) };
        return {
            ok: true,
            disasters: Array.isArray(json.disasters) ? json.disasters : [],
            sourceUsed: json.source_used || 'db',
            fallbackReason: json.fallback_reason || null,
            event: json.event || null,
        };
    } catch (err) {
        if (err.code === 'PYTHON_CONFIGURATION_ERROR') throw err;
        return { ok: false, ...internalError(err) };
    }
}

function parseTtfdRows(html) {
    const rows = html.match(/<tr[^>]*>[\s\S]*?<\/tr>/gi) || [];
    const disasters = [];

    for (const row of rows.slice(0, 10)) {
        const columns = row.match(/<td[^>]*>([\s\S]*?)<\/td>/gi);
        if (!columns || columns.length < 3) continue;

        const getText = (segment) => segment.replace(/<[^>]*>/g, '').replace(/\s+/g, ' ').trim();
        const category = getText(columns[0]);
        const content = getText(columns[1]);
        const infoRaw = getText(columns[2]);
        const infoParts = infoRaw.split(/\s+/).filter(Boolean);

        if (!category || !content) continue;

        disasters.push({
            category,
            content,
            department: infoParts[2] || '未標註單位',
            timestamp: `${infoParts[0] || ''} ${infoParts[1] || ''}`.trim(),
        });
    }

    return disasters.slice(0, 5);
}

export function fetchTtfdHtml(url, sslVerify) {
    return new Promise((resolve, reject) => {
        let parsed;
        try {
            parsed = trustedServiceUrl(url);
        } catch (e) {
            log.error('Rejected TTFD_BOARD_URL', e);
            const err = new Error('TTFD_BOARD_URL 設定錯誤');
            err.reason = 'config';
            reject(err);
            return;
        }

        const isHttps = parsed.protocol === 'https:';
        const lib = isHttps ? https : http;
        const options = {
            method: 'GET',
            hostname: parsed.hostname.replace(/^\[|\]$/g, ''),
            port: parsed.port || (isHttps ? 443 : 80),
            path: parsed.pathname + parsed.search,
            headers: {
                Accept: 'text/html',
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0.0.0',
            },
            timeout: TTFD_TIMEOUT_MS,
        };
        if (isHttps) {
            options.rejectUnauthorized = sslVerify;
            if (sslVerify) {
                const ca = getTtfdCa();  // 補中繼憑證信任鏈；讀不到則維持 Node 預設
                if (ca) options.ca = ca;
            }
        }

        const req = lib.request(options, (res) => {
            const status = res.statusCode || 0;
            let data = '';
            res.setEncoding('utf-8');
            res.on('data', (chunk) => { data += chunk; });
            res.on('end', () => {
                resolve({ status, body: data });
            });
            res.on('error', (err) => {
                err.reason = 'network';
                reject(err);
            });
        });

        req.on('timeout', () => {
            req.destroy(Object.assign(new Error('TTFD request timed out'), { reason: 'timeout' }));
        });

        req.on('error', (err) => {
            if (!err.reason) {
                if (err.code === 'CERT_HAS_EXPIRED'
                    || err.code === 'UNABLE_TO_VERIFY_LEAF_SIGNATURE'
                    || err.code === 'SELF_SIGNED_CERT_IN_CHAIN'
                    || err.code === 'DEPTH_ZERO_SELF_SIGNED_CERT'
                    || err.code === 'ERR_TLS_CERT_ALTNAME_INVALID'
                    || (err.message || '').toLowerCase().includes('cert')) {
                    err.reason = 'ssl_cert';
                } else if (err.code === 'ETIMEDOUT' || err.code === 'ESOCKETTIMEDOUT') {
                    err.reason = 'timeout';
                } else if (err.code === 'ENOTFOUND' || err.code === 'ECONNREFUSED' || err.code === 'EHOSTUNREACH') {
                    err.reason = 'network';
                } else {
                    err.reason = 'unknown';
                }
            }
            reject(err);
        });

        req.end();
    });
}

async function fetchTtfdDisasters() {
    const url = getTtfdUrl();
    const sslVerify = isSslVerifyEnabled();

    if (!sslVerify && !warnedInsecure) {
        log.warn('TTFD_SSL_VERIFY=false — SSL verification disabled for TTFD. This is INSECURE — only use for trusted endpoints with self-signed/expired certs.');
        warnedInsecure = true;
    }

    try {
        const { status, body } = await fetchTtfdHtml(url, sslVerify);
        if (status < 200 || status >= 300) {
            return {
                disasters: [],
                a2: {
                    status: 'degraded',
                    reason: `http_${status}`,
                    message: `TTFD 回傳 HTTP ${status}`,
                    url,
                },
            };
        }
        let disasters;
        try {
            disasters = parseTtfdRows(body);
        } catch (parseErr) {
            log.error('TTFD response parse failed', parseErr);
            return {
                disasters: [],
                a2: {
                    status: 'degraded',
                    reason: 'parse',
                    message: '[SOURCE_UNAVAILABLE] 看板內容格式異常，請稍後再試。',
                    url,
                },
            };
        }
        return {
            disasters,
            a2: { status: 'ok', url },
        };
    } catch (err) {
        const reason = err.reason || 'unknown';
        const friendly = {
            ssl_cert: 'TTFD 憑證驗證失敗（過期或自簽）。可於 .env.local 設 TTFD_SSL_VERIFY=false。',
            timeout:  'TTFD 連線逾時。server 可能繁忙，請稍後重試。',
            network:  '無法連線至 TTFD（網路或 DNS 問題）。',
            config:   'TTFD_BOARD_URL 設定錯誤。',
            unknown:  '[SOURCE_UNAVAILABLE] 看板資料取得失敗，請稍後再試。',
        };
        log.error('[A2] TTFD fetch failed', { reason, code: err.code || '', message: err.message || '' });
        return {
            disasters: [],
            a2: {
                status: 'degraded',
                reason,
                message: friendly[reason] || friendly.unknown,
                url: reason === 'config' ? undefined : url,
            },
        };
    }
}

async function handler(req, res) {
    const apiKey = process.env.CWA_API_KEY;

    if (!apiKey) {
        return res.status(503).json(publicResponse({
            ...publicMessage('CWA_API_KEY is not configured'),
            hint: '正式資料模式需要先設定 CWA_API_KEY，否則 A1/A2 無法抓取中央氣象署資料。',
        }));
    }

    try {
        // DEVLOG-059：兩個 CWA dataset 個別容錯。舊版共用一個 Promise.all，
        // 任一 reject 就整個 handler 走 catch 回 500——連還活著的另一半與看板資料
        // 都一起陪葬，報告根本產不出來。
        const settle = (promise) => promise.then(
            (payload) => ({ ok: true, payload }),
            (error) => ({ ok: false, error }),
        );
        const [rainfallSettled, windSettled, ttfdResult, boardDbResult] = await Promise.all([
            settle(fetchCwaDataset(apiKey, 'O-A0002-001')),
            settle(fetchCwaDataset(apiKey, 'O-A0001-001')),
            fetchTtfdDisasters(),      // 網頁爬蟲：逐分類補缺＋DB 掛掉時整包備援
            fetchBoardDbDisasters(),   // 看板 DB：A2 主資料源（DEVLOG-044）
        ]);

        const fetchedAt = new Date().toISOString();
        const rainfallResult = await resolveWeatherItem(
            'rainfall', rainfallSettled, fetchedAt, mapRainfallStations,
        );
        const windResult = await resolveWeatherItem(
            'wind', windSettled, fetchedAt, mapWindStations,
        );
        const rainfall = rainfallResult.stations;
        const wind = windResult.stations;

        // union by category：DB 優先、網頁補獨有分類；單線失敗以 null 表示。
        const webOk = !isSourceDown(ttfdResult.a2.status);
        const dbOk = !isSourceDown(boardDbResult);
        const dbRuntimeId = boardDbResult.sourceUsed || 'db';
        const dbDisasters = dbOk
            ? annotateDisasterSources(
                boardDbResult.disasters,
                dbRuntimeId,
                fetchedAt,
                getTtfdUrl(),
                boardDbResult.fallbackReason,
            )
            : null;
        const webDisasters = webOk
            ? annotateDisasterSources(ttfdResult.disasters, 'web', fetchedAt, ttfdResult.a2.url)
            : null;
        // 優先順序只讀共享 registry；目前政策必為 DB/TSV 在 web 之前。
        const boardPrecedesWeb = policyRank('disasters', dbRuntimeId) < policyRank('disasters', 'web');
        const merged = boardPrecedesWeb
            ? mergeDisasters(dbDisasters, webDisasters, {
                preferredSource: 'db', supplementalSource: 'web',
            })
            : mergeDisasters(webDisasters, dbDisasters, {
                preferredSource: 'web', supplementalSource: 'db',
            });
        let a2;
        if (dbOk) {
            const actual = candidateFor('disasters', { runtimeId: dbRuntimeId }) || primaryOf('disasters');
            a2 = {
                status: 'ok',
                source: merged.source,
                dbSource: boardDbResult.sourceUsed,   // db=直連 | tsv=本地快照備援
                sourceMode: actual.source_mode,
                fallbackReason: boardDbResult.fallbackReason || null,
                event: boardDbResult.event,
                ...(webOk ? {} : { webError: ttfdResult.a2.message }),
            };
        } else if (webOk) {
            a2 = {
                status: 'ok', source: 'web', sourceMode: 'fallback',
                dbError: boardDbResult.error, url: ttfdResult.a2.url,
            };
        } else {
            a2 = { ...ttfdResult.a2, source: 'none', dbError: boardDbResult.error };
        }
        if (!dbOk) {
            log.warn('[A2] board DB disasters failed, relying on web scrape', { error: boardDbResult.error });
        }

        return res.status(200).json(publicResponse({
            rainfall,
            wind,
            disasters: merged.disasters,
            dataStatus: {
                // DEVLOG-059：a1 不再硬寫 'ok'。三態誠實回報，前端據此上綠／黃／紅標章。
                a1: {
                    status: a1OverallStatus(rainfallResult, windResult),
                    rainfall: weatherStatusPayload(rainfallResult),
                    wind: weatherStatusPayload(windResult),
                },
                a2,
            },
            fetchTime: fetchedAt,
        }));
    } catch (error) {
        log.error('Real data API error', error);
        return res.status(500).json(publicResponse({
            ...internalError(error),
            hint: '請確認 CWA_API_KEY 是否有效，並檢查中央氣象署與消防看板外部服務連線狀態。',
        }));
    }
}

export default withApiErrors(handler);
