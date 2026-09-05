// Per-account timeline capture. Runs under `ego-browser nodejs < this-file`.
//
// The model is NOT in this loop. It is a committed script driving a browser, so
// it runs unattended under launchd exactly as it runs here. Input arrives in
// ALPHA_BATCH because stdin is the script itself. Output is NDJSON on stdout;
// the Python orchestrator owns all policy and all state.
//
// THE ONE THING THIS FILE EXISTS TO GET RIGHT:
// X virtualizes the timeline. React unmounts articles once they leave the
// viewport, so `querySelectorAll('article')` only ever returns the handful
// mounted RIGHT NOW. Scrolling N times and extracting once at the end therefore
// returns the last few posts and silently drops everything scrolled past — which
// is what our earlier runs did, and why they came back with 3-8 posts per page.
// Two defences, both required:
//   1. extract EVERY round and accumulate here in Node (this survives navigation,
//      unlike a page-side accumulator), and
//   2. scroll by LESS than a viewport so consecutive rounds overlap and nothing
//      can pass through unseen between two extractions.

import fs from 'fs'
import path from 'path'

// Config arrives as a preamble the orchestrator prepends to this file before
// piping both to `ego-browser nodejs`. It cannot arrive in the environment:
// ego-browser does not forward custom env vars to its Node runtime (PATH
// survives, ALPHA_* does not), which is verified behaviour, not a guess.
const CFG = globalThis.__ALPHA_CFG
if (!CFG) throw new Error('missing __ALPHA_CFG preamble')

const BATCH = CFG.batch || []
const EXTRACT = CFG.extract_js
const LOCATE = CFG.locate_js
const DIAGNOSE = CFG.diagnose_js
const EXPAND = CFG.expand_js
const DO_EXPAND = !!CFG.expand
const SHOT_DIR = CFG.shot_dir || ''
const SHOT_REL = CFG.shot_rel || ''
const SHOTS = !!CFG.shots
const SPACE = CFG.task_space || 'alpha timeline capture'

const emit = (o) => cliLog('JSON' + JSON.stringify(o))
const jitter = (lo, hi) => lo + Math.random() * (hi - lo)

function sessionVerdict(st) {
  if (!st) return 'SELECTOR_DRIFT'
  if (st.challenge) return 'SESSION_CHALLENGED'
  if (st.rateLimited) return 'RATE_LIMITED'
  if (st.loginWall || !st.loggedIn) return 'SESSION_EXPIRED'
  if (st.protected) return 'PROTECTED'
  if (st.empty) return 'NO_RESULTS'
  return 'SELECTOR_DRIFT'
}

await useOrCreateTaskSpace(SPACE)
await openOrReuseTab('https://x.com/home', { wait: true, timeout: 30 })

for (const acct of BATCH) {
  const handle = String(acct.handle).replace(/^@/, '')
  const t0 = Date.now()
  emit({ ev: 'account_start', handle })

  try {
    await gotoAndWait(`https://x.com/${handle}`, { timeout: 30 })
  } catch (e) {
    emit({ ev: 'account_fail', handle, why: 'NAV_TIMEOUT', detail: String(e.message || e) })
    continue
  }
  await wait(jitter(2.0, 3.5))

  let present = 0
  try {
    present = await js(`document.querySelectorAll('article[data-testid="tweet"]').length`)
  } catch {
    present = 0
  }

  if (!present) {
    const st = await js(`(${DIAGNOSE})()`).catch(() => null)
    const why = sessionVerdict(st)
    emit({ ev: 'account_fail', handle, why, detail: st })
    // A broken session poisons every remaining account — stop the whole worker
    // rather than burning the batch proving it twice.
    if (why === 'SESSION_CHALLENGED' || why === 'SESSION_EXPIRED' || why === 'RATE_LIMITED') {
      emit({ ev: 'abort', why })
      break
    }
    continue
  }

  const seen = new Set()
  const shot = new Set()
  const folded = []   // truncated posts, expanded after the scroll pass
  let kept = 0, stalls = 0, round = 0, oldRun = 0, missing = 0
  let maxId = 0n
  const floorId = BigInt(acct.floor_id || 0)
  const hwmId = BigInt(acct.hwm_id || 0)
  const bound = floorId > hwmId ? floorId : hwmId

  if (SHOT_DIR) fs.mkdirSync(path.join(SHOT_DIR, handle), { recursive: true })

  while (kept < acct.max_posts && stalls < acct.stall_limit && oldRun < 3
         && round < acct.scroll_rounds && (Date.now() - t0) / 1000 < acct.budget_s) {
    round++
    await wait(jitter(1.0, 2.2))

    let posts = []
    try {
      posts = (await js(`(${EXTRACT})()`)) || []
    } catch (e) {
      emit({ ev: 'extract_fail', handle, round, detail: String(e.message || e) })
      break
    }

    let fresh = 0
    for (const p of posts) {
      if (!p || !p.status_id) continue
      const id = BigInt(p.status_id)

      // A pinned post sits outside the timeline's ordering, so it must never
      // advance the "we have reached the end of the window" counter — otherwise
      // one pinned post from last year ends the account on round one.
      if (!p.is_pinned) oldRun = id <= bound ? oldRun + 1 : 0
      if (id <= bound) continue
      if (seen.has(p.status_id)) continue
      seen.add(p.status_id)
      fresh++
      if (id > maxId) maxId = id

      let rel = null
      let err = null
      if (SHOTS && SHOT_DIR) {
        try {
          const box = await js(`(${LOCATE})("${p.status_id}")`)
          if (box) {
            await wait(jitter(0.25, 0.7))
            const box2 = await js(`(${LOCATE})("${p.status_id}")`)
            const b = box2 || box
            const png = await cdp('Page.captureScreenshot', {
              format: 'png',
              clip: { x: b.x, y: b.y, width: b.w, height: Math.min(b.h, 3000), scale: 1 },
              captureBeyondViewport: false,
            })
            fs.writeFileSync(path.join(SHOT_DIR, handle, `${p.status_id}.png`),
                             Buffer.from(png.data, 'base64'))
            rel = `${SHOT_REL}/${handle}/${p.status_id}.png`
            shot.add(p.status_id)
          } else {
            err = 'article evicted from DOM before capture'
            missing++
          }
        } catch (e) {
          err = String(e.message || e).slice(0, 200)
          missing++
        }
      }

      if (p.truncated) folded.push(p.status_id)
      emit({ ev: 'post', handle, post: p, screenshot: rel, screenshot_error: err })
      kept++
      if (kept >= acct.max_posts) break
    }

    stalls = fresh === 0 ? stalls + 1 : 0

    // Real wheel event, and deliberately SHORTER than the viewport so rounds
    // overlap. `scrollBy` moves the document without the events X's infinite
    // scroll listens for; a wheel event is what the working Chrome run used.
    try {
      await scroll({ dy: acct.scroll_px || 700 })
    } catch {
      await scrollBy(acct.scroll_px || 700)
    }
  }

  // Second pass: recover the folded half. Done AFTER the scroll loop, never
  // during it — navigating away mid-capture would lose the scroll position and
  // the virtualized DOM with it.
  if (DO_EXPAND && folded.length) {
    for (const sid of folded) {
      try {
        await gotoAndWait(`https://x.com/${handle}/status/${sid}`, { timeout: 25 })
        await wait(jitter(1.2, 2.2))
        const full = await js(`(${EXPAND})("${sid}")`)
        if (full && full.text) {
          emit({ ev: 'expand', handle, status_id: sid, text: full.text,
                 links: full.links || [], still_truncated: !!full.still_truncated })
        }
      } catch (e) {
        emit({ ev: 'expand_fail', handle, status_id: sid,
               detail: String(e.message || e).slice(0, 160) })
      }
      await wait(jitter(1.5, 3.0))
    }
  }

  const stop = kept >= acct.max_posts ? 'cap'
    : oldRun >= 3 ? 'window'
    : stalls >= acct.stall_limit ? 'stall'
    : round >= acct.scroll_rounds ? 'rounds'
    : 'budget'

  emit({
    ev: 'account_done', handle, kept, shots: shot.size, shots_missing: missing,
    folded: folded.length,
    max_id: maxId === 0n ? null : maxId.toString(), rounds: round, stop,
    duration_s: Math.round((Date.now() - t0) / 10) / 100,
  })

  await wait(jitter(3.0, 7.0))    // profile pages rate-limit harder than search
}

emit({ ev: 'worker_done' })
