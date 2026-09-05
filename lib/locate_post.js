// Resolve one article BY STATUS ID and return its box.
//
// Never locate a post by `dom_index`. X virtualizes the timeline: React unmounts
// articles above the viewport, so the index a post had at extraction time points
// at a different post — or nothing — a moment later. The permalink is the only
// stable identity a rendered article carries.
(sid) => {
  const all = () => Array.from(document.querySelectorAll('article[data-testid="tweet"]'));
  const find = () => all().find(a =>
    Array.from(a.querySelectorAll('a[href*="/status/"]'))
      .some(x => (x.getAttribute('href') || '').includes('/status/' + sid)));
  let art = find();
  if (!art) return null;
  art.scrollIntoView({ block: 'center' });
  art = find();                       // re-find: scrolling may have re-mounted it
  if (!art) return null;
  const r = art.getBoundingClientRect();
  if (r.width < 10 || r.height < 10) return null;
  // CDP Page.captureScreenshot clips in DOCUMENT coordinates, but
  // getBoundingClientRect() is VIEWPORT-relative. Without the scroll offset the
  // clip lands near the top of the document and every capture comes back a flat
  // fill — 2-7KB PNGs that look like successes and contain nothing.
  return {
    x: Math.max(0, Math.round(r.x + window.scrollX)),
    y: Math.max(0, Math.round(r.y + window.scrollY)),
    w: Math.round(r.width),
    h: Math.round(r.height),
    dom_index: all().indexOf(art),    // logging only — nothing keys off this
  };
}
