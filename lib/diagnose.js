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
  // be read off the body like everything else.
  rateLimited: /rate limit exceeded|try again later|something went wrong.*try reloading/i
             .test(document.body.innerText.slice(0, 2000)),
  protected: /these posts are protected|account is private/i
             .test(document.body.innerText.slice(0, 2000)),
  articles:  document.querySelectorAll('article[data-testid="tweet"]').length,
})
