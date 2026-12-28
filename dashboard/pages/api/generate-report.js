import { publicMessage } from '../../lib/publicErrors';
import { withApiErrors, internalError, publicResponse } from '../../lib/apiErrors';
// API Route: /api/generate-report
// 使用 Ollama 生成災害應變中心處置報告
import { getUserFromRequest } from '../../lib/auth';
import { GenerateReportBodySchema } from '../../schemas/ApiSchemas';
import { createLogger } from '../../lib/logger';

const log = createLogger('api/generate-report');

async function handler(req, res) {
    if (req.method !== 'POST') {
        return res.status(405).json(publicResponse({ ...publicMessage('Method not allowed') }));
    }

    if (!getUserFromRequest(req)) {
        return res.status(401).json(publicResponse({ ...publicMessage('未授權') }));
    }

    const parsed = GenerateReportBodySchema.safeParse(req.body);
    if (!parsed.success) {
        return res.status(400).json(publicResponse({ ...publicMessage('Invalid request body') }));
    }
    const { data } = parsed.data;

    if (!data) {
        return res.status(400).json(publicResponse({ ...publicMessage('Missing data') }));
    }

    // 報告生成 Prompt 模板
    const prompt = `# Role
你現在是臺東縣災害應變中心 (EOC) 的資深情報官。你的任務是接收一份 JSON 格式的原始災情資料，並將其轉換為一份格式嚴謹、用語專業的「災害應變中心處置報告」。

# Context
現在時間：${new Date().toLocaleDateString('zh-TW')} ${new Date().toLocaleTimeString('zh-TW')}
事件背景：颱風/災害應變期間
輸出格式：Markdown (需要包含標題、分項編號、Markdown 表格)

# Source Data (JSON)
\`\`\`json
${JSON.stringify(data, null, 2)}
\`\`\`

# Task Requirements
請根據上述 JSON 資料，嚴格按照以下「報告模板」的結構輸出報告。若 JSON 中某個欄位沒有資料 (null 或 empty)，請填寫「無」或「統計中」，切勿自行杜撰數據。

# Report Template & Rules

## 標題區
- 格式：臺東縣災害應變中心處置報告（第 X 報）
- 統計截止時間：請從資料中的時間戳記推算
- 彙整時間：${new Date().toLocaleString('zh-TW')}

## 壹、災情簡要 (重點摘要)
1. 應變中心開設狀況：請描述開設等級與時間（例如：一級開設）。
2. 上班上課情形：請簡述。
3. 水電通訊：電力、用水、電信災情統計。
4. 交通狀況：
   - 鐵路：(台鐵、高鐵行駛狀況)
   - 公路：(主要道路封閉或預警狀況)
   - 空運：(航班取消狀況)
   - 海運：(離島船班狀況)

## 貳、重點處置作為
- 列出重要案件處理情形（若 JSON 有案件列表，請摘要）。

## 參、災害基本資料
1. 雨量：
   - 請製作 Markdown 表格，欄位包含：[測站, 鄉鎮, 1小時雨量, 3小時雨量, 24小時雨量]。
   - 使用 JSON 中的 rainfall 資料。
2. 風速：
   - 請製作 Markdown 表格，欄位包含：[測站, 鄉鎮, 風速(m/s), 風向, 陣風(m/s)]。
   - 使用 JSON 中的 wind 資料。
3. 災情通報：
   - 請根據 disasters 陣列製作表格或條列式摘要。

## 肆、應變作為
1. 撤離及收容情形：請根據資料填寫，若無資料請寫「統計中」。
2. 出動救災人員及裝備：請根據資料填寫，若無資料請寫「統計中」。

# Style Guidelines
- 語氣：正式、客觀、精簡（公文風格）。
- 數字：請使用半形阿拉伯數字（1, 2, 3）。
- 表格：必須對齊，若數值為 0 仍需顯示。
- 容錯：若 JSON 缺少某個分類的資料，請該項目顯示「無相關資訊」或「統計中」。
- 使用繁體中文。

請開始生成報告：`;

    try {
        // 呼叫 Ollama API
        const ollamaRes = await fetch('http://localhost:11434/api/generate', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                model: 'gemma4:12b',
                prompt: prompt,
                stream: false
            })
        });

        if (!ollamaRes.ok) {
            throw new Error(`Ollama API error: ${ollamaRes.status}`);
        }

        const ollamaData = await ollamaRes.json();
        const report = ollamaData.response;

        res.status(200).json(publicResponse({
            success: true,
            report: report,
            generatedAt: new Date().toISOString(),
            model: 'gemma4:12b'
        }));

    } catch (error) {
        log.error('Report generation error', error);
        res.status(500).json(publicResponse({
            success: false,
            ...internalError(error),
            hint: '請確認 Ollama 正在執行 (ollama serve) 且已載入 gemma4:12b 模型'
        }));
    }
}

export default withApiErrors(handler);
