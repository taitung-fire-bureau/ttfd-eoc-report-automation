// lib/safePath.js 與 lib/pythonCommand.js：外部設定的路徑／直譯器一律先過白名單。
import fs from 'fs';
import os from 'os';
import path from 'path';

import { isInsideDirectory, resolveConfiguredPath, sanitizePathText } from '../lib/safePath';
import { resolvePythonCommand } from '../lib/pythonCommand';
import { rebuildPathText } from '../scripts/safePathText.mjs';
import { resolvePythonCommand as scriptPythonCommand } from '../scripts/pythonCommand.mjs';

describe.each([['Next 路徑', sanitizePathText], ['Node 腳本路徑', rebuildPathText]])('%s', (_name, sanitizePathText) => {
    test.each([
        'C:\\Users\\User\\AppData\\Local\\Temp\\jest\\hitl-sessions.json',
        '/tmp/eoc/tickets.json',
        '/tmp/café/陳𠮷/😀.docx',
        '\\\\server\\share\\一般 中文.docx',
        '  /tmp/a.json  ',
        '   ',
        'data/hitl-sessions.json',
        'D:\\示例 專案\\資料\\x (1).json',
        '/app/歷年處置報告_依事件/康芮颱風_第03報_20241031-1800_正式版.docx',
        '/app/報告（測試）／全形.docx',
    ])('合法路徑原樣保留：%s', (raw) => {
        expect(sanitizePathText(raw)).toBe(raw);
    });

    test('控制字元不得被 trim 靜默移除', () => {
        expect(() => sanitizePathText('  /tmp/a.json \n')).toThrow();
    });

    test.each([
        ['控制字元', '/tmp/a\u0000b.json'],
        ['換行', '/tmp/a\nb.json'],
        ['萬用字元 *', '/tmp/*.json'],
        ['萬用字元 ?', '/tmp/a?.json'],
        ['Windows 保留字元 |', 'C:\\a|b'],
        ['引號', '/tmp/"a".json'],
        ['角括號', '/tmp/<a>.json'],
        ['反引號', '/tmp/`id`.json'],
        ['替代資料流冒號', 'C:\\data\\a.json:stream'],
        ['非磁碟代號位置的冒號', 'data/ab:c.json'],
        ['磁碟代號後又出現冒號', 'C:\\a:b'],
        ['孤立高代理', '/tmp/\ud800.json'],
        ['孤立低代理', '/tmp/\udfff.json'],
        ['C1', '/tmp/\u0085.json'],
        ['DEL', '/tmp/\u007f.json'],
        ['雙向控制', '/tmp/\u202e.json'],
        ['零寬', '/tmp/\u200b.json'],
        ['格式字元', '/tmp/\u00ad.json'],
        ['補充平面格式字元', '/tmp/\u{e0001}.json'],
        ['非字元 FFFE', '/tmp/\ufffe.json'],
        ['非字元 FFFF', '/tmp/\uffff.json'],
        ['空字串', ''],
    ])('拒絕：%s', (_label, raw) => {
        expect(() => sanitizePathText(raw, '測試路徑')).toThrow(/測試路徑/);
    });

    test('過長拒絕', () => {
        expect(() => sanitizePathText(`/${'a'.repeat(5000)}`)).toThrow();
    });

    test('非字串拒絕', () => {
        expect(() => sanitizePathText(undefined)).toThrow(TypeError);
    });

    test('錯誤訊息不含原始值', () => {
        let message = '';
        try {
            sanitizePathText('/tmp/confidential*value');
        } catch (error) {
            message = error.message;
        }
        expect(message).not.toBe('');
        expect(message).not.toContain('confidential');
    });
});

describe('resolveConfiguredPath', () => {
    const NAME = 'EOC_SAFE_PATH_TEST_VAR';
    afterEach(() => { delete process.env[NAME]; });

    test('未設定 → 回預設值', () => {
        expect(resolveConfiguredPath(NAME, '/default/x.json')).toBe('/default/x.json');
    });

    test('絕對路徑 → 正規化後採用', () => {
        const target = path.join(os.tmpdir(), 'eoc', 'x.json');
        process.env[NAME] = target;
        expect(resolveConfiguredPath(NAME, '/default/x.json')).toBe(path.normalize(target));
    });

    test('相對路徑 → 以 baseDir 解析', () => {
        process.env[NAME] = 'data/x.json';
        expect(resolveConfiguredPath(NAME, '/d', { baseDir: '/base' })).toBe(path.join('/base', 'data/x.json'));
    });

    test('含不允許字元 → 丟錯（不靜默改用預設值）', () => {
        process.env[NAME] = '/tmp/a|b.json';
        expect(() => resolveConfiguredPath(NAME, '/default/x.json')).toThrow(new RegExp(NAME));
    });
});

describe('isInsideDirectory', () => {
    const root = path.resolve('/srv/reports');

    test('子目錄內的檔案 → true', () => {
        expect(isInsideDirectory(root, path.join(root, 'a', 'b.docx'))).toBe(true);
    });

    test('名稱以 .. 開頭的子目錄仍算在內', () => {
        expect(isInsideDirectory(root, path.join(root, '..hidden', 'b.docx'))).toBe(true);
    });

    test.each([
        ['根目錄本身', root],
        ['上一層', path.join(root, '..', 'x.docx')],
        ['同前綴的兄弟目錄', `${root}-evil${path.sep}x.docx`],
    ])('%s → false', (_label, candidate) => {
        expect(isInsideDirectory(root, candidate)).toBe(false);
    });
});

describe.each([['Next Python', resolvePythonCommand], ['Node 腳本 Python', scriptPythonCommand]])('%s', (_name, resolvePythonCommand) => {
    const OLD = process.env.PYTHON;
    let tmpDir;

    beforeAll(() => {
        tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'eoc-python-'));
    });
    afterAll(() => {
        fs.rmSync(tmpDir, { recursive: true, force: true });
        if (OLD === undefined) delete process.env.PYTHON;
        else process.env.PYTHON = OLD;
    });

    test.each(['python', 'python3', 'python3.11', 'python3.123', 'py'])('直譯器名稱 %s 直接採用', (name) => {
        process.env.PYTHON = name;
        expect(resolvePythonCommand()).toBe(name);
    });

    test('存在且檔名為 python 樣式的絕對路徑 → 採用', () => {
        const exe = path.join(tmpDir, process.platform === 'win32' ? 'python.exe' : 'python3.11');
        fs.writeFileSync(exe, '');
        process.env.PYTHON = exe;
        expect(resolvePythonCommand()).toBe(path.normalize(exe));
    });

    test('存在的相對路徑以 cwd 解析，且支援 Unicode', () => {
        const dir = path.join(tmpDir, 'café 𠮷');
        fs.mkdirSync(dir);
        const exe = path.join(dir, 'python3.11');
        fs.writeFileSync(exe, '');
        process.env.PYTHON = path.relative(process.cwd(), exe);
        expect(resolvePythonCommand()).toBe(exe);
    });

    test('未設定才尋找 .venv，找不到則用 python', () => {
        delete process.env.PYTHON;
        const stat = jest.spyOn(fs, 'statSync').mockImplementation(() => { throw new Error('missing'); });
        try { expect(resolvePythonCommand()).toBe('python'); } finally { stat.mockRestore(); }
    });

    test.each([
        ['不是 python 的程式', () => { const p = path.join(tmpDir, 'calc.exe'); fs.writeFileSync(p, ''); return p; }],
        ['不存在的 python 路徑', () => path.join(tmpDir, 'missing', 'python.exe')],
        ['不存在的相對路徑', () => 'missing-venv/bin/python'],
        ['空設定', () => ''],
        ['空白設定', () => '   '],
        ['夾帶參數', () => 'python -c "print(1)"'],
        ['指令串接', () => 'python && whoami'],
    ])('%s → 明確丟錯', (_label, makeValue) => {
        const bad = makeValue();
        process.env.PYTHON = bad;
        expect(() => resolvePythonCommand()).toThrow('Python 設定無效');
    });
});
