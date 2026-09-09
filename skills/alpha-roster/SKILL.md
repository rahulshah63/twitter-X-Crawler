---
name: alpha-roster
description: "Add or remove an X account from the alpha-radar capture roster, or list what is being crawled. Works with just an API token — no ssh key and no shell on the capture host. Use when asked to add or remove a crawled account, add a handle to the roster, stop crawling or drop an account, take an account off the roster, list which accounts are being captured, or check whether a handle is in the roster."
---

# Changing the capture roster

`config/accounts.yaml` on the server is the **only** file the crawler reads.
Adding or removing an account is one entry in it. Everything below is
`scripts/roster.sh`; you should not need to read that script, and you should not
hand-edit any yaml.

**Never** `ssh` in to edit the file, and **never**
`systemctl start alpha-capture` to make a change take effect — the timer fires
every 10 minutes and picks the roster up on its own. Starting it by hand
collides with the timer and produces a confusing `status=2`.

## First: which credential do you have?

| you have | mode | writes land |
|---|---|---|
| `ALPHA_ROSTER_TOKEN` (or the admin token) | `api` | on the server, immediately |
| the ssh key at `ALPHA_KEY` | `ssh` | in the checkout, until `deploy` |

Mode is chosen automatically: **api if a token is exported, ssh otherwise.**
Force it with `ALPHA_MODE=api|ssh`. If the user gives you a token, export it and
you are in api mode — do not go looking for the ssh key.

```bash
export ALPHA_ROSTER_TOKEN=…      # the token the user gave you
```

`GET /api/health` tells you what the server accepts:
`{"auth":{"propose":…,"roster":…,"admin":…}}`. If `roster` is `false`, no roster
token is configured and only the **admin** token opens `/roster`. A `404` on
`/api/roster` means the service is running older code and needs a restart —
that is not a credential problem.

Both operations also accept an array over the API, so several accounts can be
added and removed in one call.

## Adding an account

```bash
./scripts/roster.sh check <handle>          # 1. does it exist? needs no credential
./scripts/roster.sh add <handle> <lane>     # 2. apply
./scripts/roster.sh list                    # 3. confirm it is there
```

`<lane>` is one of **`yield` `exploit` `deployment` `technical` `narrative`** —
it becomes the account's `signal_type` in the roster. Nothing orders or filters
by it (scoring and ranking were deleted on 2026-09-08; ordering is recency
everywhere), so it is provenance: what this account is here to produce. The
per-post `signal_type` a note carries is a separate, finer label from
`lib/vocab.py`, which the model assigns. Pick by what the account produces:

| lane | for |
|---|---|
| `yield` | LP/farm methodology, and the data sources an APY is checked against |
| `exploit` | contract-level diligence, exploit forensics |
| `deployment` | protocol first-party — self-reports, kept separate on purpose |
| `technical` | structural/infra, and the metrics used for falsification |
| `narrative` | flow, valuation, sentiment, and the skeptics |

In **ssh mode only**, `add`/`remove` stop at the local file — finish with
`./scripts/roster.sh deploy`, which shows the diff and asks before shipping.

## Removing an account

```bash
./scripts/roster.sh list                    # 1. confirm the exact spelling
./scripts/roster.sh remove <handle>         # 2. apply
./scripts/roster.sh list                    # 3. confirm it is gone
```

Case-insensitive, and a leading `@` is fine. The only refusal is
`@<handle> is not in the roster` — check `list` for how the roster spells it
rather than guessing. **`check` does not apply here**: whether x.com still
serves the profile has no bearing on dropping it, and a suspended or deleted
account is a reason to remove, not a blocker.

### When removing is the right call

Removal is not cleanup, it is buying back a rotation slot. Each account costs
one of the 4 visits per 10-minute run, so a slot spent on nothing is coverage
the other accounts do not get.

- **It fails every visit.** The precedent: `@spotonchain` was dropped on
  2026-09-07 as the only account in the roster reporting `SELECTOR_DRIFT` on
  every visit (`fail_streak` 3, 6 of 284 runs). Since every other account
  captured cleanly it was that profile, not a global DOM change — and it cost a
  slot on every cycle.
- **It is dead or renamed** — `check` says `NOT_FOUND`, or the profile is
  suspended.
- **The revisit interval is stretching and you want a better account in.**
  There is no hard ceiling to be "at" any more, but coverage is finite: trading
  dead weight for a live account keeps the interval where it is, while simply
  adding pushes it out.

A merely *quiet* account is **not** a reason to remove. A visit that finds
nothing still stamps `last_ok`, so quiet and broken look identical from the log
— read `fail_streak` in `alpha hwm --show` before concluding an account is
failing rather than just not posting.

### What removal actually changes

The write is followed by an index build, and the `accounts` table is
**reconciled** from the yaml rather than upserted, so:

- the account leaves `v_accounts` — it used to linger there, still being
  reported after the crawler had stopped visiting it;
- its follow edges are dropped from the `follows` table, so its co-follows stop
  voting in `v_cofollows`. A seed that left the roster is no longer one of "our"
  accounts, and its endorsements should not keep counting.

### What removal does NOT do

- **Captured posts and notes stay.** `vault/raw/*.jsonl` is the append-only
  source of truth and post ingest is not roster-filtered, so everything already
  captured remains queryable. Removing an account is not a way to purge its
  history — nothing in this skill deletes data.
- **The follow JSONL keeps the raw record.** Only what the index believes is
  scoped; `vault/graph/follows.jsonl` is untouched.
- **The high-water mark survives.** Nothing prunes `vault/state/hwm.json`, so
  **remove-then-re-add is not a reset**: the account resumes from the last
  `max_status_id` it had and will not re-capture posts it was already seen to
  have. If you need its backlog, that is a `--window-hours` pass, not a
  roster round-trip.

## Check the handle first. This is not a formality.

Of 28 candidate handles checked by hand, **3 were wrong**. A dead handle holds a
rotation slot forever and reports `kept=0`, which looks *exactly* like a merely
quiet account — nothing fails, nothing alerts, it just quietly costs coverage.

`check` is an unauthenticated GET, so it needs no credential and works from
anywhere. `EXISTS` (200) or `NOT_FOUND` (404). It **cannot** see suspended,
protected, or dormant accounts — for those, open `https://x.com/<handle>` and
look. A 200 means the handle resolves, never that it is worth a slot.

`add` runs the same check server-side and refuses a 404 handle, so you cannot
skip it by accident.

## When `add` refuses

Every one of these is a `400` with the reason in the message — read it rather
than retrying:

| message | what to do |
|---|---|
| `already in the roster` | nothing; it is being crawled |
| `unknown lane` | pick one of the five above |
| `is not a valid X handle` | letters/digits/underscore, ≤15 chars, no `@` needed |
| `x.com returns 404` | wrong handle. Ask for the right spelling — do not force it |
**There is no account-count ceiling.** An add is never refused for being the
Nth — roster size is independent of session capacity, and capacity is managed by
adding sessions. What an add *is* is **costed**: every `add` and `remove` prints
the revisit interval the change produces, and warns when it approaches the
capture window.

```
roster.yaml: +@newone [yield]  (41 accounts, ~1.71h revisit)
```

The arithmetic is `roster / 24 per hour` (4 accounts per run × 6 runs per hour).
That has to stay **inside** the capture window or a post can be published and
age out of view between two visits — silently, with the run still exiting 0 and
still reporting "no new posts". Against the default 3h window the warning starts
around 51 accounts and becomes urgent around 72.

Raising the window means `WINDOW_HOURS` in `/etc/alpha/alpha.env` — **not**
`defaults.window_hours` in the yaml, which nothing reads.

**Relay the warning to the user; do not swallow it and do not refuse the add.**
Growing the roster is their call. Being surprised by lost coverage is not.

**The arithmetic is not the authority — the measurement is.** Every Telegram
capture card reports the OBSERVED revisit (`🔄 revisit 1h42 oldest · 52m
typical · window 3h`), computed from `last_ok` in `hwm.json`. That reflects
failed runs and starved accounts, which the formula cannot see. If the two
disagree, the card is right.

## Two things that drift, and what to do about them

**1. A token-mode edit does not reach git.** The server's yaml changes and the
repo does not, so a later `deploy` from a stale checkout would silently revert
it. Whoever holds the key runs:

```bash
./scripts/roster.sh pull        # server yaml -> checkout
git commit -am "roster: +@handle" && git push
```

**2. Nothing here touches `CURATED` in `lib/select_accounts.py`** — and this
cuts **both ways**, in opposite directions. `CURATED` is the generator's source
list; `alpha follows select -o config/accounts.yaml` rebuilds the yaml from it,
wholesale. Nothing runs that on a timer, so either edit holds until a human
regenerates — and then:

| you did | regeneration does | so the edit looks |
|---|---|---|
| `add` | drops the account, it was never in `CURATED` | undone |
| `remove` | **puts the account back**, it is still in `CURATED` | undone |

Both are silent: no error, no failed run, just a roster that is not what someone
decided. So for anything meant to last, the yaml edit is half the job.

```bash
./scripts/roster.sh curated <handle> <lane>   # prints the line to add
```

For a **removal**, delete the handle's string from its lane's list in `CURATED`
and leave a comment saying why — that is the convention the `@spotonchain`
removal set, and it is what stops someone re-adding an account that was dropped
for a reason. Then regenerate and deploy so the yaml and its source agree:

```bash
./bin/alpha follows select --top 40 -o config/accounts.yaml   # without -o it only PRINTS
./scripts/roster.sh deploy
```

## Confirming it actually took

`list` shows the server's roster and is the immediate confirmation for both
`add` and `remove` — it reads the file the crawler reads.

A **removal** takes effect on the next run; a run already in flight finishes its
batch, so one more visit to a just-removed account is expected, not a failure.

An **addition** will not have posts yet. With 4 accounts visited per run every
10 minutes, a 40-account roster revisits about every 1h40 — so give it roughly
one revisit interval plus a margin before expecting anything, and read the
interval off the `add` output rather than assuming. Until its first visit the
account shows in the Telegram card's `N never visited` count.

```bash
./scripts/roster.sh status      # api health, and (ssh mode) recent runs
```

**Read the output, not the exit code.** A green run that captured nothing has
happened three times in this system's history.
