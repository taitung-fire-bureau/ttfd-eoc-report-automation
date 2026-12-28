export default function RecordWorkspaceStyles() {
  return <style jsx global>{`
    .admin-container,.history-container{max-width:1800px;margin:0 auto;color:#e2edfb;padding:24px;box-sizing:border-box}
    .admin-container .admin-header,.history-container .history-header{background:linear-gradient(135deg,#173152,#0f2037);border:1px solid #2b405b;border-radius:20px;padding:24px 28px;margin-bottom:20px}
    .admin-container h1,.history-container h1{font-size:32px;line-height:1.3;margin:12px 0}
    .admin-container .header-content p,.history-container .header-content p{color:#a9bfd9;line-height:1.7;margin-bottom:0}
    .admin-container .admin-tabs{padding:0;margin-bottom:18px;flex-wrap:wrap;gap:10px}
    .admin-container .tab{min-height:44px;font-size:15px;padding:10px 20px;background:#15253c}
    .admin-container .admin-content,.history-container .history-content{padding:0}
    .admin-container .review-layout,.history-container .history-content{display:grid;grid-template-columns:minmax(300px,360px) minmax(0,1fr);gap:20px;align-items:stretch;height:calc(100dvh - 270px);min-height:480px}
    .admin-container .review-panel,.admin-container .review-detail,.history-container .history-sidebar,.history-container .history-detail{min-width:0;min-height:0;max-height:none;background:#111c30;border:1px solid #2b405b;border-radius:18px;padding:20px;box-sizing:border-box}
    .admin-container .review-panel,.history-container .history-sidebar{display:flex;flex-direction:column;overflow:hidden}
    .admin-container .review-list,.history-container .log-list{flex:1;min-height:0;max-height:none;overflow:auto;padding-right:6px;scrollbar-gutter:stable}
    .admin-container .review-detail,.history-container .history-detail{overflow:auto;scrollbar-gutter:stable}
    .admin-container .review-layout{height:calc(100dvh - 330px)}
    .admin-container .back-link,.history-container .back-link{color:#93c5fd;text-decoration:none}
    .admin-container .back-link:hover,.history-container .back-link:hover{text-decoration:underline}
    .admin-container .review-list,.admin-container .review-detail,.history-container .log-list,.history-container .history-detail,.admin-container .table-scroll{scrollbar-color:#4b6584 #111c30;scrollbar-width:thin}
    .admin-container .stat-grid{grid-template-columns:repeat(3,minmax(0,1fr));gap:8px}
    .admin-container .stat-card{padding:10px;min-width:0}
    .admin-container .stat-label{font-size:12px;line-height:1.5}
    .admin-container .detail-header,.history-container .detail-header{flex-wrap:wrap;margin-bottom:18px;align-items:baseline}
    .admin-container .detail-id,.history-container .detail-id{overflow-wrap:anywhere;line-height:1.5}
    .admin-container .review-detail>.detail-card{margin-bottom:14px;background:#0e192b;border-color:#2b405b}
    .admin-container .review-facts,.history-container .detail-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
    .admin-container .review-facts .detail-row,.history-container .detail-item{display:flex;flex-direction:column;align-items:flex-start;justify-content:flex-start;gap:6px;border:0;background:#14233a;border-radius:10px;padding:12px;min-width:0;line-height:1.6}
    .admin-container .detail-row>span,.history-container .detail-item>span{overflow-wrap:anywhere;text-align:left}
    .admin-container .detail-label,.history-container .label{font-size:13px;color:#91acca}
    .admin-container .note-box,.history-container .note-card{max-height:280px;overflow:auto;line-height:1.75;white-space:pre-wrap;overflow-wrap:anywhere}
    .admin-container .review-item-target,.history-container .log-meta{overflow-wrap:anywhere;line-height:1.6}
    .admin-container .table-scroll{max-height:calc(100dvh - 370px);min-height:180px;overflow:auto;scrollbar-gutter:stable}
    .admin-container .data-table{min-width:680px;line-height:1.6}
    .admin-container .data-table th{position:sticky;top:0;background:#1a2d48;z-index:1;color:#b9d2ef}
    .admin-container .data-table td{max-width:380px;overflow-wrap:anywhere}
    .admin-container .kpi-grid{grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:14px}
    .admin-container .kpi-card{background:#14233a;border-color:#2b405b;border-radius:14px;padding:18px;min-width:0}
    .admin-container .kpi-hint{line-height:1.65;overflow-wrap:anywhere}
    .admin-container .panel-header{flex-wrap:wrap;gap:12px}
    .admin-container{--accent:#67e8f9;--accent-border:#277d8d;--accent-bg:#103441}
    .admin-container[data-section="users"],.admin-container [data-tone="users"],[data-tone="cyan"]{--accent:#67e8f9;--accent-border:#277d8d;--accent-bg:#103441}
    .admin-container[data-section="logs"],.admin-container [data-tone="logs"],[data-tone="blue"]{--accent:#93c5fd;--accent-border:#3b72b1;--accent-bg:#172e50}
    .admin-container[data-section="reviews"],.admin-container [data-tone="reviews"],[data-tone="purple"]{--accent:#d8b4fe;--accent-border:#8650b5;--accent-bg:#302045}
    .admin-container[data-section="kpi"],.admin-container [data-tone="kpi"],[data-tone="green"]{--accent:#6ee7b7;--accent-border:#278367;--accent-bg:#103b32}
    .admin-container .section-badge{display:inline-flex;align-items:center;gap:8px;padding:6px 14px;border:1px solid var(--accent-border);border-radius:999px;background:var(--accent-bg);color:var(--accent);font-size:13px;font-weight:700}
    .admin-container .admin-tabs .tab{color:var(--accent);border:1px solid var(--accent-border);border-radius:999px;background:var(--accent-bg);font-weight:700;display:inline-flex;align-items:center;gap:8px;transition:box-shadow .15s,background .15s}
    .admin-container .admin-tabs .tab.active{box-shadow:0 0 0 2px var(--accent),0 0 20px var(--accent-bg)}
    .admin-container .admin-tabs .tab:hover{box-shadow:0 0 0 1px var(--accent)}
    .admin-container .admin-tabs .tab:focus-visible{outline:2px solid white;outline-offset:4px}
    .admin-container .panel-header h2,.admin-container .detail-header h2{color:var(--accent);border-left:4px solid var(--accent);padding-left:12px}
    .admin-container .admin-content>.panel,.admin-container .review-panel,.admin-container .review-detail{border-top:3px solid var(--accent-border)}
    .admin-container .review-item.active{border-color:var(--accent);background:var(--accent-bg)}
    .admin-container .data-table th{color:var(--accent);background:var(--accent-bg)}
    .admin-container .kpi-section-title{color:#6ee7b7;border-left:4px solid #34d399;padding-left:12px}
    .admin-container .kpi-card{border-top:2px solid #278367}
    [data-tone="orange"]{--accent:#fdba74;--accent-border:#88572b;--accent-bg:#382c20}
    [data-tone="yellow"]{--accent:#fde047;--accent-border:#827124;--accent-bg:#33301b}
    .history-container .history-tab{padding:3px;border-color:transparent;background:transparent}
    .history-container .history-tab.active{border-color:#e2e8f0;background:#263449;box-shadow:0 0 12px #93c5fd30}
    .history-container .panel{border-radius:16px;margin-bottom:14px}
    .history-container .panel:has(.panel-header [data-color="blue"]){border-top:3px solid #60a5fa}
    .history-container .panel:has(.panel-header [data-color="orange"]){border-top:3px solid #fb923c}
    .history-container .panel:has(.panel-header [data-color="green"]){border-top:3px solid #34d399}
    .history-container .panel:has(.panel-header [data-color="yellow"]){border-top:3px solid #facc15}
    .history-container .panel:has(.panel-header [data-color="purple"]){border-top:3px solid #c084fc}
    .history-container .kpi-card:has([data-color="blue"]){background:#172e50;border-color:#3b72b1}
    .history-container .kpi-card:has([data-color="green"]){background:#103b32;border-color:#278367}
    .history-container .kpi-card:has([data-color="red"]){background:#361e2b;border-color:#713845}
    .history-container .kpi-card:has([data-color="blue"]) .kpi-value{color:#93c5fd}
    .history-container .kpi-card:has([data-color="green"]) .kpi-value{color:#6ee7b7}
    .history-container .kpi-card:has([data-color="red"]) .kpi-value{color:#fda4af}
    .history-container .kpi-value{font-size:28px;margin-top:10px}
    .history-container .log-summary>span{border-radius:999px;padding:3px 8px;background:#172e50;color:#93c5fd;font-weight:700}
    .history-container .log-summary>span:nth-child(2){background:#103b32;color:#6ee7b7}
    .history-container .log-summary>span:nth-child(3){background:#361e2b;color:#fda4af}
    .history-container .history-detail .kpi-grid{grid-template-columns:repeat(3,minmax(0,1fr))}
    .history-container .kpi-card{min-width:0;padding:20px}
    .history-container .history-detail .kpi-card .kpi-value{font-size:36px}
    .history-container .detail-item .value,.history-container .note-card{font-size:19px}
    .history-container .detail-item .label,.history-container .log-time,.history-container .log-meta{font-size:15px}
    .history-container .detail-header h2{font-size:24px}
    .history-container .detail-header .record-badge{font-size:24px}
    .history-container .disclosure-badge{font-size:18px}
    .history-container .history-tab{border-radius:12px;padding:9px 14px}
    .history-container .log-summary{flex-wrap:wrap;gap:6px;font-size:17px}
    .history-container .log-summary>span{border-radius:6px}
    @media(max-width:600px){.history-container .history-detail .kpi-grid{grid-template-columns:1fr}}
    @media(max-width:1000px){
      .admin-container,.history-container{padding:14px}
      .admin-container .review-layout,.history-container .history-content{grid-template-columns:1fr;height:auto;min-height:0}
      .admin-container .review-list,.history-container .log-list{max-height:320px;flex:auto}
      .admin-container .review-detail,.history-container .history-detail{max-height:75dvh}
    }
    @media(max-width:600px){.admin-container .review-facts,.history-container .detail-grid{grid-template-columns:1fr}.admin-container h1,.history-container h1{font-size:26px}}
  `}</style>;
}
