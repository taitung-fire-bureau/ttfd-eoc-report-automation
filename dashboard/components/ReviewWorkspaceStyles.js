/** Shared by the inline review and its portal tab; never changes review decisions. */
export default function ReviewWorkspaceStyles() {
  return <style jsx global>{`
    .a6-modal { font-family:system-ui,"Microsoft JhengHei",sans-serif; line-height:1.75; text-align:left; }
    .a6-modal *, .a6-modal *::before { box-sizing:border-box; }
    .a6-modal p { margin:12px 0; }
    .a6-modal .review-final { margin-top:24px; }
    .a6-modal #a6-section-01 { border-top:3px solid #fbbf24; }
    .a6-modal #a6-section-02 { border-top:3px solid #a78bfa; }
    .a6-modal #a6-section-03 { border-top:3px solid #34d399; }
    .a6-modal .a6-section-heading { margin:0 0 20px; padding-bottom:16px; border-bottom:1px solid #34465f; }
    .a6-modal .a6-section-heading>span:first-child { font-size:23px; color:#e4edf9; }
    .a6-modal .a6-overview button { min-width:0; line-height:1.6; }
    .a6-modal .a6-overview button:nth-child(1) { border-color:#947337; }
    .a6-modal .a6-overview button:nth-child(2) { border-color:#7960a8; }
    .a6-modal .a6-overview button:nth-child(3) { border-color:#358570; }
    .a6-modal .a6-overview button>span:not(.a6-step-badge) { color:#e1eaf8; font-size:18px; }
    .a6-modal .a6-page-actions button { font-size:15px; padding:8px 12px; }
    .a6-modal .banner { text-align:left; line-height:1.8; padding:18px 22px; }
    .a6-modal .a6-alert-group summary { padding:6px 0; font-size:18px; font-weight:700; color:#f9d58b; }
    .a6-modal .a6-alert-group ol { padding-left:32px; max-height:420px; overflow:auto; scrollbar-gutter:stable; }
    .a6-modal .a6-alert-group li { padding:8px 8px 12px; border-bottom:1px solid #5c473a; }
    .a6-modal .a6-alert-group li:last-child { border-bottom:0; }
    .a6-modal .evidence-history { padding:20px; background:#0e1b2e; }
    .a6-modal .evidence-history>header { flex-wrap:wrap; }
    .a6-modal .review-insights { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:16px; margin:20px 0; align-items:start; }
    .a6-modal .review-insights>section { min-width:0; margin:0; padding:20px; height:100%; }
    .a6-modal .score-scope { --review-accent:#a8ceff; --review-tint:#192f4b; }
    .a6-modal .rewrite-history { --review-accent:#d6bcff; --review-tint:#30243f; }
    .a6-modal .chapter-review { --review-accent:#ffd49a; --review-tint:#3c2c1e; }
    .a6-modal .review-records { --review-accent:#8adfc5; --review-tint:#143a34; }
    .a6-modal .confirmation { --review-accent:#ffe18b; --review-tint:#3a321b; }
    .a6-modal .revisions { --review-accent:#a8ceff; --review-tint:#192f4b; }
    .a6-modal :is(.score-scope,.rewrite-history,.chapter-review,.review-records,.confirmation,.revisions)>h4 {
      display:inline-flex; align-items:center; gap:10px; max-width:100%; margin:0 0 10px;
      border:1px solid var(--review-accent); border-radius:999px; padding:7px 16px;
      background:var(--review-tint); color:var(--review-accent); font-size:18px; line-height:1.5;
    }
    .a6-modal :is(.score-scope,.rewrite-history,.chapter-review,.review-records,.confirmation,.revisions)>h4::before {
      content:""; flex:0 0 12px; width:12px; height:12px; border-radius:50%;
      background:radial-gradient(circle at 30% 25%,#fff,var(--review-accent) 60%);
    }
    .a6-modal .review-insights p { font-size:16px; line-height:1.8; color:#cbd9eb; }
    .a6-modal .review-insights .headline { font-size:18px; color:#f0e8ff; }
    .a6-modal summary { line-height:1.7; overflow-wrap:anywhere; }
    .a6-modal summary:focus-visible { outline:2px solid #7dd3fc; outline-offset:5px; border-radius:4px; }
    .a6-modal :is(.confirmation,.review-records,.revisions) { margin-top:24px; padding:20px; }
    .a6-modal .hint { font-size:15px; color:#bdcde1; line-height:1.8; }
    .a6-modal .approval-note-helper { min-width:0; margin:24px 0; padding:22px; border:1px solid #378976; border-radius:16px; background:#102a2b; }
    .a6-modal .approval-note-helper legend { padding:6px 16px; border:1px solid #378976; border-radius:999px; background:#143a34; color:#8ce6c9; font-size:19px; font-weight:750; }
    .a6-modal .approval-note-fields { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:20px; margin:20px 0; }
    .a6-modal .approval-note-fields label { display:flex; flex-direction:column; gap:8px; min-width:0; color:#dbece9; font-weight:650; }
    .a6-modal .approval-note-helper :is(input:not([type=checkbox]),select,textarea) { width:100%; min-width:0; padding:12px; font:inherit; font-size:16px; color:#f0f7ff; background:#0e1b2c; border:1px solid #526d81; border-radius:8px; color-scheme:dark; }
    .a6-modal .approval-attestation { display:flex; align-items:flex-start; gap:12px; padding:16px; margin:18px 0; background:#183c36; border-radius:10px; }
    .a6-modal .approval-attestation input { flex:0 0 auto; width:20px; height:20px; margin-top:5px; accent-color:#34d399; }
    .a6-modal .approval-notes-label-row { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:12px; margin:22px 0 12px; }
    .a6-modal textarea#a6-review-notes { width:100%; min-height:190px; padding:20px; font-family:inherit; font-size:22px; line-height:1.85; color:#edf4ff; resize:vertical; }
    .a6-modal .actions { gap:14px; align-items:center; }
    .a6-modal .actions>.hint { flex-basis:100%; }
    @media(max-width:1200px) { .a6-modal .review-insights { grid-template-columns:1fr; } }
    @media(max-width:720px) { .a6-modal .approval-note-fields { grid-template-columns:1fr; } .a6-modal .approval-note-helper { padding:16px; } .a6-modal .evidence-history { padding:12px; } }
  `}</style>;
}
