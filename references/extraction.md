# X DOM extraction

X is a React app with generated class names. `data-testid` attributes are the
only handholds worth using, and they still change every few months. Read this
before editing `EXTRACT_JS` in `scripts/capture_feed.py`.

## Selector table

| What | Selector | Notes |
|---|---|---|
| Post container | `article[data-testid="tweet"]` | Also matches ads and "who to follow" shells — those lack a `/status/` link, which is why extraction drops anything without one |
| Permalink + timestamp | `time[datetime]` → `closest('a[href*="/status/"]')` | Most reliable route to the status ID. Don't scrape the ID from the container |
| Status ID | regex `/\/status\/(\d+)/` on that href | |
| Author block | `[data-testid="User-Name"]` | `innerText` gives `["Display Name", "@handle", "·", "2h"]`; pick the line starting with `@` |
| Post text | `[data-testid="tweetText"]` | **Not unique** — a quote-post has two. The first is the outer post |
| Verified badge | `[data-testid="icon-verified"]` | Weak signal; verification is purchasable |
| Repost banner | `[data-testid="socialContext"]` | Also fires for "pinned" and "X liked" — treat as a soft penalty, not a filter |
| Media | `[data-testid="tweetPhoto"]`, `video` | |
| Reply / repost / like / bookmark | `[data-testid="reply" \| "retweet" \| "like" \| "bookmark"]` | Counts live in `aria-label`, not text |
| Views | `a[href$="/analytics"]` | Only present on your own posts and some others; expect `null` often |

## Parsing counts

Take the count from `aria-label`, not from visible text. The label is a full
sentence with the raw number: `"1,234 Likes. Like"`, `"12 replies. Reply"`. The
visible text is abbreviated (`1.2K`) and lives in a nested
`[data-testid="app-text-transition-container"]` that animates, so reading it
mid-transition gives partial values.

The parser strips commas, matches `([\d.]+)\s*([KMB])?` and multiplies. It
returns `null` rather than `0` for a missing element — the difference between
"zero likes" and "could not read likes" matters when scoring by velocity.

Localization breaks this: a non-English UI has different label wording, but the
leading number still parses, so the regex is deliberately loose about the words.

## Virtualization

The timeline recycles DOM nodes. A post scrolled well past is removed from the
DOM entirely, so:

- extract **every** scroll round, not once at the end
- dedupe by `status_id`, never by DOM position
- screenshot during the same round the post was extracted in, while the node is
  still mounted; `dom_index` is only valid for that round

Scroll deltas are randomized partly to look human and partly because a fixed
delta reliably skips tall cards (long quote-posts, multi-image grids).

## When it breaks

Symptom: zero candidates on a feed that clearly has posts.

1. Run with `--headless` off and watch — a login wall or an "unusual activity"
   challenge is the most common cause, and it looks identical to a selector
   failure from the script's side.
2. If the feed renders fine but extraction returns nothing, run with
   `--dump-html`, open a saved article, and find the current attribute for
   whichever field went null.
3. Update the selector **and this table** in the same change.

## What is deliberately not done here

- No API keys, no session-token export, no request replay. The scripts drive a
  real browser with a profile the user logged into by hand.
- No parallel sessions, no aggressive paging. The pacing defaults exist so a
  personal research session stays within what a person could plausibly read.
- Automated collection is against X's ToS regardless of pacing. For volume or
  reliability, the paid API is the supported path.
