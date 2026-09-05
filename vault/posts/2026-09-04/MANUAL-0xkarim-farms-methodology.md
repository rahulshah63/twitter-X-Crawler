---
id: x-MANUAL-0xkarim-farms-methodology
url: https://x.com/0xKarim
captured_at: 2026-09-04T06:35:15.532233+00:00
posted_at: null
author:
  handle: @0xKarim
  display_name: Karim
  verified: true
metrics:
  replies: null
  reposts: null
  likes: null
  bookmarks: null
  views: null
alpha_score: null
signal_type: [narrative, technical]
confidence: medium
actionability: verify
entities:
  tokens: [$USDG, $WETH]
  protocols: [Revert Finance, Rialto, stonksonchain]
  chains: []
  orgs: [Robinhood]
  people: [@econoar]
  contracts: []
relations:
  - {subject: @econoar, predicate: founded, object: stonksonchain}
screenshot: MANUAL-0xkarim-farms-methodology.png
tags: [yield, rwa, lp, method]
---
# Methodology for finding RWA/tokenized-stock LP pools instead of memecoin LPs

![capture](MANUAL-0xkarim-farms-methodology.png)

## Post

> good methodology for finding lucrative farms rn:
> 
> 1. check stonksonchain(.)lol by @econoar to get an intuition of which stocks are being most used as meme base pairs
> 2. verify the stock on @rialto_xyz explorer to make sure its legit - great explorer btw
> 3. go on @revertfinance -> Create position -> filter by RWA and robinhood, find stock pools paired against USDG or WETH
> 4. Add liquidity to existing pools, or set up new ones if you know how
> 
> note: checking "top positions" on @revertfinance is all direct memecoin LPs, extremely high APR but very high chance you get rekt when it rugs and you are left holding the bag.
> 
> my advice is to focus on LPing stocks against USDG or WETH (or even some other asset if you think you can set up a high volume route) and still be able to make money off the memecoin craze without playing rugpull roulette

— [@0xKarim](https://x.com/0xKarim)

## Why it matters

A reusable screening method rather than a single call: use stonksonchain to see which tokenized stocks are actually being used as meme base pairs, verify on the Rialto explorer, then filter Revert Finance by RWA/Robinhood for pools paired against USDG or WETH. The author's own framing is the substantive part - he explicitly argues against the highest-APR positions on Revert because those are direct memecoin LPs where the APR is compensation for rug risk, not edge. Worth filing as method; the specific pools it points at are unverified and change daily.

## How to verify

- Open Revert Finance, filter RWA + Robinhood, confirm USDG/WETH stock pools exist at meaningful depth rather than a handful of dust pools
- Check which chain these pools are on - not stated in the post
- Cross-check a named stock token on the Rialto explorer before assuming it is the legitimate wrapper

## What would falsify this

- RWA/Robinhood filter returns pools too thin to enter without dominating the pool
- Fee income on stock/USDG pairs is below impermanent-loss drag, making the whole approach worse than not LPing
- The tokenized stock wrappers turn out to have redemption or transfer restrictions that break the LP thesis

## Follow-ups

- [ ] Add @econoar, @rialto_xyz, @revertfinance to the source list if the method checks out
- [ ] Recheck pool depth in two weeks - RWA pool composition moves fast
