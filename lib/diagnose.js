// Session-state probe. ONE copy, injected by both the Python search path and
// the Node timeline worker — a probe that disagrees with itself between paths
// is worse than no probe, because only one of them would ever be fixed.
() => ({
  loggedIn:  !!document.querySelector('[data-testid="SideNav_AccountSwitcher_Button"]'),
  loginWall: /\/(login|i\/flow|i\/jf)/.test(location.pathname),
  challenge: /arkose|denied|suspended|locked|unusual activity/i
             .test(document.body.innerText.slice(0, 3000)),
  empty:     /no results for|try searching for something else|doesn.t exist/i
             .test(document.body.innerText.slice(0, 2000)),
  // X answers a soft rate-limit with a page, not a status code, so this has to
  // be read off the body like everything else. The wording varies by surface,
  // and anything missed here does not fail loudly — it falls through to the
  // SELECTOR_DRIFT catch-all and gets reported as a markup change, which sends
  // the next reader looking in the wrong place. "temporarily limited" is X's
  // own phrasing, observed on this host during a login attempt.
  rateLimited: new RegExp([
               'rate limit exceeded',
               'temporarily limited',          // "We've temporarily limited your login"
               'too many requests',
               'over the limit',
               'try again later',
               'try again in a few',
               'something went wrong.*try reloading',
               // X renders a CURLY apostrophe, so don'?t misses don\u2019t. Match any
               // single character there rather than guessing which quote X used.
               'something went wrong.*don.?t fret',   // X's classic timeline error
               ].join('|'), 'i')
             .test(document.body.innerText.slice(0, 2000)),
  protected: /these posts are protected|account is private/i
             .test(document.body.innerText.slice(0, 2000)),
  articles:  document.querySelectorAll('article[data-testid="tweet"]').length,
})
