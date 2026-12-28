// QA 回饋預覽的隱私遮罩（DEVLOG-035 T8 補強）。
// questionPreview 會被寫進審核佇列 / admin UI，使用者問句可能夾帶 email、電話、
// 身分證、帳密。這裡在「存預覽前」做最小遮罩；hash 仍以原始 question 計算（同題聚合不受影響）。
//
//   redactPii(text) → 將 PII 片段替換為標記字串（[email] / [電話] / [身分證] / [已遮蔽]）
//
// 設計對齊 backend/services/privacy/regexes.py 的邊界處理：CJK 在 Unicode 屬 word char，
// 故不用 \b，改用非英數 / 非數字 lookaround，允許中文緊接數字仍能命中。
// 純正規表達式、無外部相依、不做 NER（Node route 不接 Python 模組）。

const NOT_ALNUM_BEFORE = '(?<![A-Za-z0-9])';
const NOT_ALNUM_AFTER = '(?![A-Za-z0-9])';
const NOT_DIGIT_BEFORE = '(?<!\\d)';
const NOT_DIGIT_AFTER = '(?!\\d)';

// email（local/domain 限 ASCII，避免把前後中文一起吃進來）
const RE_EMAIL = /(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+(?![A-Za-z0-9-])/g;

// 身分證號（首字英文 + 1/2 + 8 碼數字）
const RE_NATIONAL_ID = new RegExp(`${NOT_ALNUM_BEFORE}[A-Z][12]\\d{8}${NOT_ALNUM_AFTER}`, 'g');

// 行動電話 09xx-xxx-xxx / 市話 0x-xxxx-xxxx（分隔符可有可無）
const RE_PHONE_MOBILE = new RegExp(`${NOT_DIGIT_BEFORE}09\\d{2}[-\\s]?\\d{3}[-\\s]?\\d{3}${NOT_DIGIT_AFTER}`, 'g');
const RE_PHONE_LANDLINE = new RegExp(`${NOT_DIGIT_BEFORE}0[2-8][-\\s]?\\d{3,4}[-\\s]?\\d{4}${NOT_DIGIT_AFTER}`, 'g');

// 帳號 / 密碼片語：保留關鍵詞，只遮後面的值（避免把整句洗掉）。
// 命中「密碼是 xxx」「password: xxx」「帳號 xxx」「pwd=xxx」等；值取到下一個空白 / 中文標點為止。
const RE_CREDENTIAL = /(密碼|密語|帳號|帳密|password|passwd|pwd|account|acct)\s*(?:是|為|：|:|=|\s)\s*([^\s，。、；,;]+)/gi;

export function redactPii(text) {
    if (typeof text !== 'string' || !text) return text;
    return text
        .replace(RE_EMAIL, '[email]')
        .replace(RE_NATIONAL_ID, '[身分證]')
        .replace(RE_PHONE_MOBILE, '[電話]')
        .replace(RE_PHONE_LANDLINE, '[電話]')
        .replace(RE_CREDENTIAL, (_m, keyword) => `${keyword}[已遮蔽]`);
}

export const _patterns = { RE_EMAIL, RE_NATIONAL_ID, RE_PHONE_MOBILE, RE_PHONE_LANDLINE, RE_CREDENTIAL };
