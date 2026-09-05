// Full text of a single post, read from its own permalink page.
//
// A feed article truncates at ~280 chars behind a "Show more" fold, and the
// folded half is often the half worth having: the Chrome-harness run found two
// of its top three posts only earned that rank after expansion, and the post it
// named — the axiom/gmgn two-tier market-structure one — carried its entire
// argument below the fold.
//
// On a permalink page the focal post is the FIRST article, and its tweetText is
// rendered unfolded.
(sid) => {
  const arts = Array.from(document.querySelectorAll('article[data-testid="tweet"]'));
  const focal = arts.find(a =>
    Array.from(a.querySelectorAll('a[href*="/status/"]'))
      .some(x => (x.getAttribute('href') || '').includes('/status/' + sid))) || arts[0];
  if (!focal) return null;
  const el = focal.querySelector('[data-testid="tweetText"]');
  if (!el) return null;
  return {
    text: el.innerText,
    still_truncated: !!focal.querySelector('[data-testid="tweet-text-show-more-link"]'),
    links: Array.from(focal.querySelectorAll('a[href^="http"]'))
      .map(a => a.href)
      .filter(h => !h.includes('x.com/') && !h.includes('twitter.com/')),
  };
}
