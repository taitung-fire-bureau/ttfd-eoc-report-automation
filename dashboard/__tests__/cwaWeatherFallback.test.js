// 路徑乙（dashboard /api/data）的 CWA 備援（DEVLOG-059）。
//
// 這裡守的是兩件事：
//   ① 單一 CWA dataset 失敗**不得再回 HTTP 500**（舊版兩個 dataset 共用一個
//      Promise.all，任一 reject 整包陪葬，連看板資料都拿不到）。
//   ② dataStatus.a1 不再硬寫 'ok'，要誠實區分 即時／歷史備援／過期／無資料。
import { EventEmitter } from 'events';

import { spawn } from 'child_process';
import https from 'node:https';

import handler, { mapRainfallStations } from '../pages/api/data';

jest.mock('node:https', () => ({ request: jest.fn() }));
jest.mock('child_process', () => ({ spawn: jest.fn(), spawnSync: jest.fn() }));

const RAINFALL_ID = 'O-A0002-001';
const WIND_ID = 'O-A0001-001';

function cwaPayload(stationId, kind) {
    const station = {
        StationId: stationId,
        StationName: '卑南測站',
        ObsTime: { DateTime: '2026-08-28T09:00:00+08:00' },
        GeoInfo: { CountyName: '臺東縣', TownName: '臺東市' },
    };
    if (kind === 'rainfall') {
        station.RainfallElement = {
            Past1hr: { Precipitation: 8.2 },
            Past3hr: { Precipitation: 42.5 },
            Past24hr: { Precipitation: 126 },
        };
    } else {
        station.WeatherElement = {
            WindSpeed: 12.5,
            WindDirection: 270,
            GustInfo: { PeakGustSpeed: 18.6 },
        };
    }
    return { records: { Station: [station] } };
}

/** 依 request path 片段分流：{ 'O-A0002-001': {json} | {error} }，未命中一律 error。 */
function mockHttps(routes) {
    https.request.mockImplementation((options, cb) => {
        const req = new EventEmitter();
        req.destroy = jest.fn();
        req.end = jest.fn(() => {
            const path = options.path || '';
            const hit = Object.entries(routes).find(([fragment]) => path.includes(fragment));
            if (!hit || hit[1].error) {
                process.nextTick(() => req.emit('error', new Error(hit ? hit[1].error : 'no route')));
                return;
            }
            const res = new EventEmitter();
            res.setEncoding = jest.fn();
            res.statusCode = 200;
            process.nextTick(() => {
                cb(res);
                res.emit('data', JSON.stringify(hit[1].json));
                res.emit('end');
            });
        });
        return req;
    });
}

/** 依 scriptPath 分流 spawn 回應；回傳呼叫計數器。 */
function mockSpawn(responses) {
    const calls = { board_query: 0, weather_fallback_query: 0 };
    spawn.mockImplementation((cmd, args) => {
        const scriptPath = String(args?.[0] || '');
        const key = Object.keys(calls).find((name) => scriptPath.includes(name));
        if (key) calls[key] += 1;
        const child = new EventEmitter();
        child.stdout = new EventEmitter();
        child.stdout.setEncoding = jest.fn();
        child.stderr = new EventEmitter();
        child.stderr.setEncoding = jest.fn();
        child.stdin = Object.assign(new EventEmitter(), { write: jest.fn(), end: jest.fn() });
        child.kill = jest.fn();
        process.nextTick(() => {
            const body = key && responses[key];
            if (body) child.stdout.emit('data', JSON.stringify(body));
            child.emit('close', 0);
        });
        return child;
    });
    return calls;
}

function fallbackResponse({ status = 'fallback', stations = 1, obsTime = '2026-08-28T08:20:00+08:00' } = {}) {
    return {
        ok: true,
        item: 'rainfall',
        status,
        freshness: status === 'stale' ? 'stale' : 'fallback',
        stations: Array.from({ length: stations }, () => ({
            StationId: 'C0Z200',
            StationName: '卑南測站',
            ObsTime: { DateTime: obsTime },
            GeoInfo: { CountyName: '臺東縣', TownName: '臺東市' },
            RainfallElement: {
                Past10Min: { Precipitation: 1.5 },
                Past1hr: { Precipitation: 6.0 },
                Past24hr: { Precipitation: 88 },
            },
            WeatherElement: {
                WindSpeed: 7.7,
                WindDirection: 180,
                GustInfo: { PeakGustSpeed: 12.1 },
            },
        })),
        observationTime: obsTime,
        ageMinutes: status === 'stale' ? 260 : 40,
        maxAgeMinutes: 180,
        reason: `trigger=source_down; item=rainfall${status === 'stale' ? '; stale=true' : ''}`,
        warning: status === 'stale' ? '備援資料已超過新鮮度門檻' : '已自動改用歷史觀測庫備援',
    };
}

function mockRes() {
    const res = {};
    res.status = jest.fn(() => res);
    res.json = jest.fn(() => res);
    return res;
}

async function run() {
    const res = mockRes();
    await handler({ method: 'GET' }, res);
    return {
        statusCode: res.status.mock.calls[0]?.[0],
        body: res.json.mock.calls[0]?.[0],
    };
}

beforeEach(() => {
    jest.clearAllMocks();
    process.env.CWA_API_KEY = 'test-key';
});

describe('/api/data CWA 備援', () => {
    test('兩個 dataset 都正常時 a1 為 ok，且一次都不查備援', async () => {
        mockHttps({
            [RAINFALL_ID]: { json: cwaPayload('C0Z200', 'rainfall') },
            [WIND_ID]: { json: cwaPayload('C0Z200', 'wind') },
        });
        const calls = mockSpawn({ board_query: { ok: false, error: 'no db' } });

        const { statusCode, body } = await run();

        expect(statusCode).toBe(200);
        expect(body.dataStatus.a1.status).toBe('ok');
        expect(body.dataStatus.a1.rainfall.status).toBe('ok');
        expect(body.dataStatus.a1.rainfall.freshness).toBe('live');
        expect(calls.weather_fallback_query).toBe(0);
        expect(body.rainfall[0]._source.sourceMode).toBe('primary');
    });

    test('單一 dataset 失敗不得回 500，改用備援並標成 degraded', async () => {
        mockHttps({
            [RAINFALL_ID]: { error: 'socket hang up' },
            [WIND_ID]: { json: cwaPayload('C0Z200', 'wind') },
        });
        const calls = mockSpawn({
            board_query: { ok: false, error: 'no db' },
            weather_fallback_query: fallbackResponse(),
        });

        const { statusCode, body } = await run();

        expect(statusCode).toBe(200);
        expect(calls.weather_fallback_query).toBe(1);   // 只有壞掉的那一項才 spawn
        expect(body.dataStatus.a1.status).toBe('degraded');
        expect(body.dataStatus.a1.rainfall).toMatchObject({
            status: 'fallback',
            freshness: 'fallback',
            sourceMode: 'fallback',
            obsTime: '2026-08-28T08:20:00+08:00',
            maxAgeMinutes: 180,
        });
        expect(body.dataStatus.a1.rainfall.errorCode).toBe('INTERNAL_ERROR');
        expect(body.dataStatus.a1.rainfall.error).not.toContain('socket hang up');
        expect(body.dataStatus.a1.wind.status).toBe('ok');
        expect(body.rainfall).toHaveLength(1);
        expect(body.rainfall[0]._source).toMatchObject({
            sourceSystem: 'WEATHER_STORE',
            sourceMode: 'fallback',
            freshness: 'fallback',
        });
        expect(body.rainfall[0]._source.fallbackReason).toContain('trigger=source_down');
        expect(body.wind[0]._source.sourceMode).toBe('primary');
    });

    test('備援過期時標成 stale，不得冒充即時', async () => {
        mockHttps({
            [RAINFALL_ID]: { error: 'ETIMEDOUT' },
            [WIND_ID]: { json: cwaPayload('C0Z200', 'wind') },
        });
        mockSpawn({
            board_query: { ok: false, error: 'no db' },
            weather_fallback_query: fallbackResponse({ status: 'stale' }),
        });

        const { statusCode, body } = await run();

        expect(statusCode).toBe(200);
        expect(body.dataStatus.a1.rainfall.status).toBe('stale');
        expect(body.rainfall[0]._source.freshness).toBe('stale');
    });

    test('即時與備援皆失效時回空陣列，不得填任何推估值', async () => {
        mockHttps({
            [RAINFALL_ID]: { error: 'ETIMEDOUT' },
            [WIND_ID]: { error: 'ETIMEDOUT' },
        });
        mockSpawn({
            board_query: { ok: false, error: 'no db' },
            weather_fallback_query: { ok: true, status: 'unavailable', stations: [], reason: 'empty_store', warning: '無可用備援' },
        });

        const { statusCode, body } = await run();

        expect(statusCode).toBe(200);
        expect(body.rainfall).toEqual([]);
        expect(body.wind).toEqual([]);
        expect(body.dataStatus.a1.status).toBe('error');
        expect(body.dataStatus.a1.rainfall.status).toBe('unavailable');
        expect(body.dataStatus.a1.rainfall.warning).toBe('無可用備援');
    });

    test('備援 CLI 本身壞掉時降級為無資料，仍不得 500', async () => {
        mockHttps({
            [RAINFALL_ID]: { error: 'ETIMEDOUT' },
            [WIND_ID]: { json: cwaPayload('C0Z200', 'wind') },
        });
        mockSpawn({
            board_query: { ok: false, error: 'no db' },
            weather_fallback_query: { ok: false, error: 'sqlite locked' },
        });

        const { statusCode, body } = await run();

        expect(statusCode).toBe(200);
        expect(body.rainfall).toEqual([]);
        expect(body.dataStatus.a1.rainfall.status).toBe('unavailable');
        expect(body.dataStatus.a1.rainfall.fallbackReason).not.toContain('sqlite locked');
        expect(body.dataStatus.a1.rainfall.fallbackReason).toContain('系統暫時無法完成操作');
    });
});

describe('mapRainfallStations 備援標註', () => {
    const payload = { records: { Station: fallbackResponse().stations } };

    test('預設仍是 CWA primary，且不帶 freshness 以外的變動', () => {
        const row = mapRainfallStations(payload, '2026-08-28T01:00:00.000Z')[0];
        expect(row._source.sourceSystem).toBe('CWA_API');
        expect(row._source.sourceMode).toBe('primary');
        expect(row._source.freshness).toBe('live');
        expect(row._source.endpoint).toContain('O-A0002-001');
    });

    test('指定 weather_store 時來源九欄改成備援，且不帶 CWA endpoint', () => {
        const row = mapRainfallStations(payload, '2026-08-28T01:00:00.000Z', {
            runtimeId: 'weather_store',
            freshness: 'stale',
            fallbackReason: 'trigger=source_down; stale=true',
        })[0];
        expect(row._source.sourceSystem).toBe('WEATHER_STORE');
        expect(row._source.sourceMode).toBe('fallback');
        expect(row._source.sourceLocator).toBe('weather_observations');
        expect(row._source.freshness).toBe('stale');
        expect(row._source.endpoint).toBeUndefined();
    });
});
