// Shared DOM extraction. Injected by BOTH paths:
//   - lib/search_capture.py  (Playwright, schedulable)
//   - Claude in Chrome       (javascript_tool, interactive)
// Keeping one file means a selector fix lands in both at once.
// Verified against live x.com on 2026-09-04: all 11 selectors matched.
() => {
  const parseCount = (el) => {
    if (!el) return null;
    // aria-label carries the raw number ("557 Likes. Like"); visible text is
    // abbreviated AND animates, so reading it mid-transition gives junk.
    const label = el.getAttribute('aria-label') || '';
    const m = label.replace(/,/g, '').match(/([\d.]+)\s*([KMB])?/i);
    if (!m) return null;                       // e.g. bookmark reads just "Bookmark"
    let n = parseFloat(m[1]);
    const s = (m[2] || '').toUpperCase();
    if (s === 'K') n *= 1e3;
    if (s === 'M') n *= 1e6;
    if (s === 'B') n *= 1e9;
    return Math.round(n);
  };

  return Array.from(document.querySelectorAll('article[data-testid="tweet"]'))
    .map((art, idx) => {
      const timeEl = art.querySelector('time[datetime]');
      const permalink = timeEl ? timeEl.closest('a[href*="/status/"]') : null;
      const href = permalink ? permalink.getAttribute('href') : null;
      const idMatch = href ? href.match(/\/status\/(\d+)/) : null;
      if (!idMatch) return null;               // ad, or a "who to follow" shell

      const nameBlock = art.querySelector('[data-testid="User-Name"]');
      const nameText = nameBlock ? nameBlock.innerText.split('\n').filter(Boolean) : [];
      const textEl = art.querySelector('[data-testid="tweetText"]');
      // Only a link to a DIFFERENT status id is a quoted post. Filtering on
      // `h !== href` is not enough: a post's own /analytics and /photo/1 links
      // are different hrefs pointing at the same status, which made
      // quoted_handle fire on every post including plain ones.
      const ownId = idMatch[1];
      const quoted = Array.from(art.querySelectorAll('a[href*="/status/"]'))
        .map(a => (a.getAttribute('href') || '')
                    .match(/^\/([A-Za-z0-9_]{1,15})\/status\/(\d+)/))
        .filter(m => m && m[2] !== ownId);

      return {
        status_id: idMatch[1],
        url: 'https://x.com' + href,
        handle: (nameText.find(t => t.startsWith('@')) || '').trim(),
        display_name: nameText.length ? nameText[0] : null,
        verified: !!art.querySelector('[data-testid="icon-verified"]'),
        posted_at: timeEl ? timeEl.getAttribute('datetime') : null,
        text: textEl ? textEl.innerText : '',
        links: Array.from(art.querySelectorAll('a[href^="http"]'))
          .map(a => a.href)
          .filter(h => !h.includes('x.com/') && !h.includes('twitter.com/')),
        mentions: (() => {
          const self = (nameText.find(t => t.startsWith('@')) || '').trim().toLowerCase();
          return Array.from(new Set(
            Array.from(art.querySelectorAll('a[href^="/"]'))
              .map(a => a.getAttribute('href'))
              .filter(h => /^\/[A-Za-z0-9_]{1,15}$/.test(h))
              .map(h => '@' + h.slice(1))))
            // The author's own profile link sits in every article; counting it
            // as a mention gave every post a self-edge in the graph.
            .filter(m => m.toLowerCase() !== self);
        })(),
        quoted_handle: quoted.length ? '@' + quoted[0][1] : null,
        // A post cut off at "Show more" is where methodology posts hide their
        // actual method — a feed-only run captured @0xKarim's one-line follow-up
        // and missed the four numbered steps it referred to. Flag it so the
        // caller can open the permalink instead of judging a fragment.
        truncated: !!art.querySelector('[data-testid="tweet-text-show-more-link"]')
                   || /\bShow more\b\s*$/.test((textEl ? textEl.innerText : '').trim()),
        has_media: !!art.querySelector('[data-testid="tweetPhoto"], video'),
        // socialContext carries BOTH "X reposted" and "Pinned" on a profile
        // timeline, so the flag alone cannot tell them apart — and a pinned post
        // is not a repost, it is an out-of-order post. Keep the text.
        social_context: (() => {
          const el = art.querySelector('[data-testid="socialContext"]');
          return el ? el.innerText.trim().slice(0, 80) : null;
        })(),
        is_pinned: /^pinned/i.test(
          (art.querySelector('[data-testid="socialContext"]') || {}).innerText || ''),
        is_repost: (() => {
          const el = art.querySelector('[data-testid="socialContext"]');
          if (!el) return false;
          return !/^pinned/i.test(el.innerText || '');
        })(),
        is_quote: art.querySelectorAll('[data-testid="tweetText"]').length > 1,
        metrics: {
          replies:   parseCount(art.querySelector('[data-testid="reply"]')),
          reposts:   parseCount(art.querySelector('[data-testid="retweet"]')),
          likes:     parseCount(art.querySelector('[data-testid="like"]')),
          bookmarks: parseCount(art.querySelector('[data-testid="bookmark"]')),
          views:     parseCount(art.querySelector('a[href$="/analytics"]')),
        },
        dom_index: idx,
      };
    }).filter(Boolean);
}
