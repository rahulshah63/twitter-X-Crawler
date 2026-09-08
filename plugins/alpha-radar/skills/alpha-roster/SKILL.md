---
name: alpha-roster
description: "Add or remove an X account from the alpha-radar capture roster, or list what is being crawled. Works with just an API token — no ssh key and no shell on the capture host. Use when asked to add/remove/list crawled accounts, add a handle to the roster, or check whether an account is being captured."
---

# Changing the capture roster

`config/accounts.yaml` on the server is the **only** file the crawler reads.
Adding an account is one entry in it. Everything below is `scripts/roster.sh`;
you should not need to read that script, and you should not hand-edit any yaml.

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

## The whole procedure

```bash
./scripts/roster.sh check <handle>          # 1. does it exist? needs no credential
./scripts/roster.sh add <handle> <lane>     # 2. apply
./scripts/roster.sh list                    # 3. confirm it is there
```

`<lane>` is one of **`yield` `exploit` `deployment` `technical` `narrative`** —
it becomes the account's `signal_type` and the ranking reads it. Pick by what
the account produces:

| lane | for |
|---|---|
| `yield` | LP/farm methodology, and the data sources an APY is checked against |
| `exploit` | contract-level diligence, exploit forensics |
| `deployment` | protocol first-party — self-reports, kept separate on purpose |
| `technical` | structural/infra, and the metrics used for falsification |
| `narrative` | flow, valuation, sentiment, and the skeptics |

Removing:

```bash
./scripts/roster.sh remove <handle>
```

In **ssh mode only**, `add`/`remove` stop at the local file — finish with
`./scripts/roster.sh deploy`, which shows the diff and asks before shipping.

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
| `past the ~40 ceiling` | see below |

**The 40 ceiling is real.** Load does not rise with roster size — it is
`accounts_per_run × runs_per_hour` either way — but the revisit interval is
`roster / 24 per hour` and must stay **inside** `window_hours` (3), or posts
fall out of the window before we look. Raise `window_hours` to 6 in the yaml
`defaults:` first; only then `ALPHA_FORCE=1`. Do not force past it just to make
a command succeed — say why it refused and let the user decide.

## Two things that drift, and what to do about them

**1. A token-mode edit does not reach git.** The server's yaml changes and the
repo does not, so a later `deploy` from a stale checkout would silently revert
it. Whoever holds the key runs:

```bash
./scripts/roster.sh pull        # server yaml -> checkout
git commit -am "roster: +@handle" && git push
```

**2. Nothing here touches `CURATED` in `lib/select_accounts.py`.** That is the
generator's source list. Nothing regenerates on a timer, so an account added
here is crawled indefinitely — until someone runs
`alpha follows select -o config/accounts.yaml`, when it disappears with no error
and no failed run. If the account is meant to be permanent, say so and paste the
line from:

```bash
./scripts/roster.sh curated <handle> <lane>
```

## Confirming it actually took

`list` shows the server's roster and is the immediate confirmation. The account
will not have posts yet: with 4 accounts visited per run every 10 minutes, a
40-account roster revisits about every 1h40, so give it ~2h before expecting
anything.

```bash
./scripts/roster.sh status      # api health, and (ssh mode) recent runs
```

**Read the output, not the exit code.** A green run that captured nothing has
happened three times in this system's history.
