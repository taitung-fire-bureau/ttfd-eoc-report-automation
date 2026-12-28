import Head from 'next/head';
import Link from 'next/link';

// 公開頁（無需登入）：說明成果發表影片的製作方法。對應 docs/filming/成果展影片/GUIDE.md
const ACTS = [
  { n: '①', t: '開場氛圍', s: '0–16s', d: '颱風夜 + 標題卡「當每 3 小時就要一份處置報告」',
    how: 'v5 sky_storm.jpg 做 Ken Burns + CSS 雨絲/閃電，網頁動畫 → Playwright 錄影' },
  { n: '②', t: '實機 Demo', s: '16–60s', d: '真儀表板一鍵產報：A1–A6 卡片流動 → Agent B 評分 → A6 人工覆核',
    how: '螢幕錄影真正的儀表板，全程「模擬資料」，字幕標註數字來源' },
  { n: '③', t: '成果收尾', s: '60–90s', d: '量化數字滾動（35／20／168）+ 金句「AI 加速，人負責」',
    how: '網頁數字動畫 → Playwright 錄影' },
];
const TOOLS = [
  ['實機／動畫錄影', 'Playwright（.venv Chromium）1920×1080 錄 webm'],
  ['合成／疊字幕／混音', 'ffmpeg：xfade 交叉淡接、overlay 疊字幕、amix 混旁白'],
  ['旁白', 'Windows 內建繁中語音 Microsoft Hanhan（zh-TW）離線合成，零雲端零版權'],
  ['配色／字體', '對齊 v5：深藍 #0B2742、橘 #EF7438、紙白 #F7F4ED、Microsoft JhengHei'],
];
const METRICS = [
  ['35', '報重產・零差異', '山陀兒事件 --all 逐報重產'],
  ['20', '看板資料表・直連', '看板資料庫即時直讀範圍'],
  ['168', '自動化測試・全數通過', '三項 P0 改善落地後測試套件'],
];

export default function Guide() {
  return (
    <div className="wrap">
      <Head><title>成果發表影片 · 製作方法｜EOC</title></Head>

      <header className="hero">
        <p className="eyebrow">臺東縣消防局 · 災害應變中心</p>
        <h1>成果發表影片 <span>· 製作方法</span></h1>
        <p className="lead">一支約 90 秒、以「螢幕錄影真正的儀表板」為主體的成果片：颱風夜開場 → 實機 Demo → 量化收尾。<br />
          每個畫面統計都對得回系統實際輸出；全程模擬資料，無真實個資。</p>
        <div className="links">
          <Link href="/">回儀表板</Link>
          <span className="file">EOC成果發表_v1.mp4 · 1920×1080 · 30fps</span>
        </div>
      </header>

      <section className="panel">
        <h2>三幕結構</h2>
        <div className="acts">
          {ACTS.map((a) => (
            <div className="act" key={a.n}>
              <div className="act-h"><b>{a.n}</b><span className="tt">{a.t}</span><em>{a.s}</em></div>
              <p className="d">{a.d}</p>
              <p className="how">{a.how}</p>
            </div>
          ))}
        </div>
      </section>

      <section className="panel">
        <h2>用到的工具（皆本機、可重現）</h2>
        <ul className="tools">
          {TOOLS.map(([k, v]) => (<li key={k}><b>{k}</b><span>{v}</span></li>))}
        </ul>
      </section>

      <section className="panel accent">
        <h2>怎麼用「模擬資料」避免個資</h2>
        <ol className="steps">
          <li>資料來源切「<b>模擬資料</b>」→ 走 <code>/api/data-mock</code>，只讀本機 fixture，不呼叫正式 CWA／消防局來源。</li>
          <li>每筆災情皆以「<b>【模擬演練】</b>」開頭，無任何真實姓名、電話、地址。</li>
          <li>畫面右上角常駐角標「<b>模擬資料 DEMO · 全程無真實個資</b>」對觀眾明示。</li>
          <li>成片抽樣多個時間點逐格檢查，確認無真實個資入鏡。</li>
        </ol>
      </section>

      <section className="panel">
        <h2>量化成果（對齊 v5 簡報第 9 頁）</h2>
        <div className="metrics">
          {METRICS.map(([num, lab, src]) => (
            <div className="m" key={lab}><div className="num">{num}</div><div className="lab">{lab}</div><div className="src">{src}</div></div>
          ))}
        </div>
      </section>

      <section className="panel">
        <h2>如何重現</h2>
        <pre className="code">{`# 1) 起儀表板（Ollama 供 A5 潤飾與 Agent B 評分）
cd dashboard; npm run build:safe
$env:LLM_PROVIDER='ollama'; npx next start -p 3000

# 2) 在 docs/filming/成果展影片/build/ 產各段素材
python record_demo.py                 # 錄真儀表板
python record_html.py intro.html 16 intro
python record_html.py outro.html 30 outro
python gen_captions.py                # 字幕 PNG
powershell -File narrate.ps1          # 旁白 wav（Microsoft Hanhan）
python assemble.py                    # 合成 → EOC成果發表_v1.mp4`}</pre>
        <p className="foot">全部文字／數字集中在 <code>narration.txt</code> 與 <code>gen_captions.py</code>，改字只改這兩處。想換 AI 生成開場，把 mp4 放到 <code>intro/ai_intro.mp4</code> 後重跑 <code>assemble.py</code> 即可。</p>
      </section>

      <footer className="sig">臺東縣消防局 · EOC 災害處置報告自動化　—　AI 加速，人負責</footer>

      <style jsx>{`
        .wrap{min-height:100vh;background:#0B2742;color:#eaf2fb;padding:56px 40px 80px;
          font-family:"Microsoft JhengHei","Noto Sans TC",sans-serif;max-width:1180px;margin:0 auto;}
        .hero{margin-bottom:40px;}
        .eyebrow{color:#8fb3d6;letter-spacing:.34em;font-weight:700;font-size:15px;margin-bottom:14px;}
        h1{font-size:52px;font-weight:800;line-height:1.12;margin:0 0 18px;}
        h1 span{color:#EF7438;}
        .lead{font-size:19px;color:#cfe0f2;line-height:1.7;max-width:900px;}
        .links{margin-top:22px;display:flex;gap:16px;align-items:center;flex-wrap:wrap;}
        .links :global(a){background:#EF7438;color:#221000;font-weight:800;padding:11px 22px;border-radius:10px;text-decoration:none;}
        .links .file{color:#8fb3d6;font-size:14px;}
        .panel{background:#0e2f4f;border:1px solid #1c476f;border-radius:18px;padding:30px 34px;margin-bottom:24px;}
        .panel.accent{border-color:#EF7438;background:#12314f;}
        h2{font-size:23px;font-weight:800;margin:0 0 20px;color:#fff;}
        .acts{display:grid;grid-template-columns:repeat(3,1fr);gap:18px;}
        .act{background:#0b2742;border:1px solid #1c476f;border-radius:14px;padding:20px;}
        .act-h{display:flex;align-items:baseline;gap:10px;margin-bottom:12px;}
        .act-h b{color:#EF7438;font-size:30px;}
        .act-h .tt{font-size:20px;font-weight:800;}
        .act-h em{margin-left:auto;color:#8fb3d6;font-style:normal;font-size:14px;font-weight:700;}
        .act .d{font-size:15px;color:#dbe8f6;line-height:1.6;margin:0 0 10px;}
        .act .how{font-size:13.5px;color:#93b2d2;line-height:1.6;border-top:1px solid #1c476f;padding-top:10px;}
        .tools{list-style:none;padding:0;margin:0;display:grid;gap:12px;}
        .tools li{display:grid;grid-template-columns:220px 1fr;gap:16px;align-items:baseline;
          padding-bottom:12px;border-bottom:1px solid #163a5c;}
        .tools b{color:#f4b22f;font-size:16px;}
        .tools span{color:#dbe8f6;font-size:15.5px;line-height:1.6;}
        .steps{margin:0;padding-left:22px;display:grid;gap:12px;}
        .steps li{font-size:16px;line-height:1.7;color:#eaf2fb;}
        .steps b{color:#f4b22f;}
        code{background:#071c30;color:#9cd0f0;padding:2px 7px;border-radius:5px;font-size:14px;}
        .metrics{display:grid;grid-template-columns:repeat(3,1fr);gap:20px;}
        .m{background:#0b2742;border:1px solid #1c476f;border-radius:14px;padding:24px;text-align:center;}
        .m .num{font-size:64px;font-weight:800;color:#EF7438;line-height:1;}
        .m .lab{margin-top:12px;font-size:18px;font-weight:700;}
        .m .src{margin-top:8px;font-size:13px;color:#8fb3d6;}
        .code{background:#05101d;border:1px solid #163a5c;border-radius:12px;padding:20px;overflow-x:auto;
          font-family:Consolas,monospace;font-size:14px;line-height:1.7;color:#cfe0f2;}
        .foot{margin-top:16px;font-size:14.5px;color:#a9c4e0;line-height:1.7;}
        .sig{text-align:center;color:#8fb3d6;letter-spacing:.16em;font-size:15px;margin-top:40px;}
        @media (max-width:820px){.acts,.metrics{grid-template-columns:1fr;}.tools li{grid-template-columns:1fr;}h1{font-size:38px;}}
      `}</style>
    </div>
  );
}
