// A2 雙源合併純函式測試（lib/a2Merge，DEVLOG-044）。
import { mergeDisasters, a2SourceLabel } from '../lib/a2Merge';

const db = [
    { category: '停班停課', content: '蘭嶼綠島停班課', department: '人事處' },
    { category: '交通運輸(道路)', content: '管制3處', department: '交工處' },
];
const web = [
    { category: '停班停課', content: '網頁版停班課', department: '人事處' },
    { category: '水位警戒', content: '卑南溪警戒', department: '水利科' },
];

describe('mergeDisasters', () => {
    test('雙源都有：DB 為底，網頁只補 DB 沒有的分類（同分類 DB 優先）', () => {
        const { disasters, source } = mergeDisasters(db, web);
        expect(source).toBe('db+web');
        expect(disasters).toHaveLength(3);
        // 同分類（停班停課）採 DB 版
        expect(disasters.find((d) => d.category === '停班停課').content).toBe('蘭嶼綠島停班課');
        // 網頁獨有分類補進來
        expect(disasters.find((d) => d.category === '水位警戒')).toBeTruthy();
    });

    test('網頁無新分類：source 仍為 db', () => {
        const { disasters, source } = mergeDisasters(db, [web[0]]);
        expect(source).toBe('db');
        expect(disasters).toHaveLength(2);
    });

    test('DB 掛（null）：整包退網頁備援', () => {
        const { disasters, source } = mergeDisasters(null, web);
        expect(source).toBe('web');
        expect(disasters).toBe(web);
    });

    test('網頁掛（null）或空：純 DB', () => {
        expect(mergeDisasters(db, null).source).toBe('db');
        expect(mergeDisasters(db, []).source).toBe('db');
    });

    test('兩邊都掛：空清單 source none', () => {
        expect(mergeDisasters(null, null)).toEqual({ disasters: [], source: 'none' });
    });

    test('DB 成功但空清單＋網頁有料：網頁分類全補進（source db+web）', () => {
        const { disasters, source } = mergeDisasters([], web);
        expect(source).toBe('db+web');
        expect(disasters).toHaveLength(2);
    });
});

describe('a2SourceLabel', () => {
    test('已知來源翻白話、未知回 null', () => {
        expect(a2SourceLabel('db')).toContain('看板資料庫');
        expect(a2SourceLabel('db+web')).toContain('補缺');
        expect(a2SourceLabel('web')).toContain('備援');
        expect(a2SourceLabel(undefined)).toBeNull();
    });
});
