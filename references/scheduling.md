# Scheduling

## Split the pipeline first

Do not schedule the whole pipeline. Schedule Stage 1 only.

| Stage | Cost | How it runs |
|---|---|---|
| 1 — collect candidates + screenshots | cheap, no model | `alpha-capture.timer`, every 10 min |
| 1.5 — classify | cheap, no model | inside `index build`, same run |
| 2 — read, judge, write notes | **model calls per post** | `alpha-notes.path`, **event-driven** |

`run_capture.sh` is Stage 1 and 1.5. It never calls a model — the only thing it
does about notes is write `vault/state/notes-trigger`, which `alpha-notes.path`
watches. That keeps the founding invariant ("no model runs in the crawl") while
still getting a note within a minute of a post landing.

**Stage 2 is deliberately not on a timer.** A timer either polls when there is
nothing to do, or lags a post by up to its interval. Capture already knows the
exact moment posts arrive. `NOTES_LIMIT` caps the tokens per pass, so a burst
drains across successive captures instead of in one expensive run.

Stage 3 used to be "wiki + social graph rebuild". Both were deleted on
2026-09-08: the pages were generated once and never regenerated, so 41 of 43
account pages named handles no longer on the roster. The live read surface is
Datasette over `index.db`.

## On every 5 minutes

That is 288 runs a day, and it will not do what you want:

- **X will notice.** 288 authenticated sessions a day from one profile, forever,
  is well outside what a person does. The realistic outcome is rate limiting,
  then a login challenge, then a locked account. This is the risk that actually
  matters — not the scraping itself, but losing the account.
- **The timeline barely moves in 5 minutes.** Dedupe via `.seen.json` means most
  runs return zero new posts. You pay the full detection risk for ~nothing.
- **The queue outruns you.** Even at a 5% keep rate, 288 runs generate more
  candidates than anyone reviews, and an unreviewed queue is just a worse
  timeline.

**What actually captures fast-moving alpha** is a narrower source, not a
tighter loop. A 30-account list checked four times a day surfaces more real
signal than the home timeline checked every 5 minutes, because the filtering
happened when you built the list.

Recommended cadences:

| Use | Interval | Config |
|---|---|---|
| Curated list, normal | 4x/day | `0 8,12,16,20 * * *` |
| Active market, wider net | hourly, waking hours | `0 6-23 * * *` |
| Aggressive but survivable | every 15 min, waking hours | `*/15 6-23 * * *` |
| What you asked for | every 5 min | `*/5 * * * *` — see above |

If you do run at 5 minutes, at minimum keep `ACTIVE_HOURS=6-23`, `MAX_POSTS=8`,
`SCROLL_ROUNDS=3`, and use a **secondary X account** you can afford to lose. The
lockfile, jitter, and the 5-failure auto-disable in `run_capture.sh` exist
specifically because tight schedules fail in ways loose ones don't.

## cron (Linux)

```cron
*/15 6-23 * * * VAULT=$HOME/alpha-vault SOURCE=list:1234567890 \
  ACTIVE_HOURS=6-23 /path/to/scripts/run_capture.sh
```

`crontab -e` to install. Verify with `tail -f ~/alpha-vault/capture.log`.

## launchd (macOS)

cron works but macOS sleeps it. `~/Library/LaunchAgents/com.you.alphacapture.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict>
  <key>Label</key><string>com.you.alphacapture</string>
  <key>ProgramArguments</key>
  <array><string>/path/to/scripts/run_capture.sh</string></array>
  <key>EnvironmentVariables</key><dict>
    <key>VAULT</key><string>/Users/you/alpha-vault</string>
    <key>SOURCE</key><string>list:1234567890</string>
    <key>ACTIVE_HOURS</key><string>6-23</string>
  </dict>
  <key>StartInterval</key><integer>900</integer>
  <key>RunAtLoad</key><false/>
</dict></plist>
```

`launchctl load ~/Library/LaunchAgents/com.you.alphacapture.plist`.
`StartInterval` is seconds — 900 = 15 min, 300 = 5 min.

Headful Chromium needs a logged-in GUI session. If the Mac is locked or asleep
the run fails; that is what the failure counter catches.

## Cowork

Cowork can run scheduled tasks, but the setup lives in the Cowork app, not in
this chat — I can't create the schedule for you from here, and I don't have its
current docs, so check `support.claude.com` for the exact steps.

Point the scheduled task at Stage 1 and leave the judgment out of it:

> Run `scripts/run_capture.sh` with `VAULT=~/alpha-vault` and
> `SOURCE=list:<id>`. Report the queue depth. Do not analyze anything.

Then keep a separate, manual task for the part that needs judgment:

> Drain the alpha queue: read `queue.jsonl`, apply the rubric in
> `references/analysis-rubric.md`, write notes for keepers, log rejects with
> reasons, rebuild the social graph, append to `log.md`.

Running the review on a schedule too is possible but not advised — unsupervised
batch judgment is exactly where a keep rate quietly drifts and the vault fills
with mediocre notes, and the reject reasons stop being worth anything.

## Health check

The scheduler failing silently is the common failure, not the scraper failing
loudly. Once a week:

```bash
grep -c FAILED ~/alpha-vault/capture.log        # should be near zero
tail -5 ~/alpha-vault/capture.log               # should be recent
wc -l ~/alpha-vault/queue.jsonl                 # should not be growing forever
ls ~/alpha-vault/.capture.disabled 2>/dev/null  # exists = auto-disabled
```

A queue that only grows means collection is outpacing review — lower the
frequency or raise `MIN_SCORE`, rather than letting it rot.
