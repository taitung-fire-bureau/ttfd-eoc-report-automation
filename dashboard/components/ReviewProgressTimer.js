import {useEffect, useState, useRef} from 'react';

export default function ReviewProgressTimer() {
  const figure = useRef(null);
  const [reducedMotion, setReducedMotion] = useState(false);
  useEffect(() => {
    const media = figure.current?.ownerDocument.defaultView?.matchMedia?.('(prefers-reduced-motion: reduce)');
    if (!media) return;
    const update = () => setReducedMotion(media.matches);
    update(); media.addEventListener?.('change', update);
    return () => media.removeEventListener?.('change', update);
  }, []);
  const motion = (values) => !reducedMotion && <animateTransform attributeName="transform" type="rotate" values={values} dur="0.7s" repeatCount="indefinite" />;
  const [started] = useState(() => Date.now());
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const interval = setInterval(() => setSeconds(Math.floor((Date.now() - started) / 1000)), 1000);
    return () => clearInterval(interval);
  }, [started]);
  const label = `${String(Math.floor(seconds / 60)).padStart(2,'0')}:${String(seconds % 60).padStart(2,'0')}`;
  return <span className="timer" role="timer" aria-label="重新檢核已用時間">
    <svg ref={figure} viewBox="0 0 48 48" width="34" height="34" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="3.5" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="31" cy="8" r="4" fill="currentColor" stroke="none" />
      <path d="M34 8l3 2-3 1M28 15L23 29" />
      <g className="arm back">{motion('5 26 18;-20 26 18;5 26 18')}<path d="M26 18L30 27L38 23" /></g>
      <g className="leg back">{motion('35 23 29;-35 23 29;35 23 29')}<path d="M23 29L16 36L9 33" /></g>
      <g className="arm front">{motion('-20 26 18;5 26 18;-20 26 18')}<path d="M26 18L32 25L39 20" /></g>
      <g className="leg front">{motion('-35 23 29;35 23 29;-35 23 29')}<path d="M23 29L31 35L27 44" /></g>
    </svg>重新檢核 <time>{label}</time>
    <style jsx>{`
      .timer{display:inline-flex;align-items:center;gap:10px;background:#172f50;border:1px solid #6085b8;border-radius:20px;padding:6px 14px;color:#bfdbfe;margin:10px 0}
      time{font-variant-numeric:tabular-nums;font-weight:700}.back{opacity:.55}
    `}</style>
  </span>;
}
