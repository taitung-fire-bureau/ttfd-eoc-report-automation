import { useEffect, useRef, useState } from 'react';

export default function AlertGroup({ group, children }) {
  const [open, setOpen] = useState(false);
  const section = useRef(null);
  const id = `alerts-${group.card}`;
  const contentId = `${id}-content`;

  useEffect(() => {
    let frame;
    const document = section.current.ownerDocument;
    const window = document.defaultView;
    const reveal = () => {
      setOpen(true);
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => section.current?.scrollIntoView({ block: 'start' }));
    };
    const fromHash = () => {
      try { if (decodeURIComponent(window.location.hash.slice(1)) === id) reveal(); } catch { /* Invalid URL fragment. */ }
    };
    // Also handle clicking the same destination again after automatic collapse.
    const fromClick = event => {
      const target = event.target.closest?.('[data-alert-target], a[href^="#alerts-"]');
      if (!target) return;
      try {
        const destination = target.dataset.alertTarget || decodeURIComponent(target.getAttribute('href').slice(1));
        if (destination === id) reveal();
      } catch { /* Invalid URL fragment. */ }
    };
    fromHash();
    window.addEventListener('hashchange', fromHash);
    document.addEventListener('click', fromClick);
    return () => {
      cancelAnimationFrame(frame);
      window.removeEventListener('hashchange', fromHash);
      document.removeEventListener('click', fromClick);
    };
  }, [id]);

  useEffect(() => {
    if (!open || typeof IntersectionObserver === 'undefined') return undefined;
    let seen = false;
    const Observer = section.current.ownerDocument.defaultView.IntersectionObserver || IntersectionObserver;
    const observer = new Observer(([entry]) => {
      if (entry.isIntersecting) seen = true;
      else if (seen) setOpen(false);
    }, { threshold: 0 });
    observer.observe(section.current);
    return () => observer.disconnect();
  }, [open]);

  return <section ref={section} id={id} className="alert-group">
    <header>
      <h3><a href={group.href}>對應方格：{group.card}・{group.label}</a></h3>
      <button type="button" aria-expanded={open} aria-controls={contentId} onClick={() => setOpen(value => !value)}>
        {open ? '收合' : '展開'}（{group.items.length} 項）{open ? ' ▴' : ' ▾'}
      </button>
    </header>
    <div id={contentId} hidden={!open}>{open && children}</div>
    <style jsx>{`
      .alert-group{scroll-margin-top:24px;text-align:left;margin:14px 0;padding:14px 18px;border:1px solid #704343;border-radius:10px;min-width:0}
      .alert-group:target{outline:2px solid #facc15;outline-offset:2px}
      header{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
      h3{font-size:16px;margin:0}a{color:inherit}
      button{border:1px solid #c99583;border-radius:8px;background:#44282b;color:#ffe0d6;padding:7px 12px;font:inherit;cursor:pointer;white-space:nowrap}
      button:focus-visible{outline:2px solid #facc15;outline-offset:3px}
      .alert-group :global(ol){margin:16px 0 0;padding-inline-start:2.8em;padding-inline-end:8px;list-style-position:outside}
      .alert-group :global(li){padding-inline-start:6px;margin-bottom:16px;overflow-wrap:anywhere}
      .alert-group :global(li:last-child){margin-bottom:0}
      .alert-group :global(li p){margin:0 0 8px}
    `}</style>
  </section>;
}
