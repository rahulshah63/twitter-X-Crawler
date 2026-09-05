# Using alpha-radar as a reviewer

You do not need a checkout. The skills talk to the Datasette instance over HTTP.

## 1. Install

```
/plugin marketplace add elitraOS/alpha-radar
/plugin install alpha-radar@alpha-radar
```

Private repo, so you need GitHub access first — `gh auth login` (or an SSH key
on the org) is enough.

## 2. Point it at the data

```
Use these credentials:
  username: alpha
  password: <ask>

against the Datasette instance at https://<host>

Read the unreviewed queue, look at the screenshots, falsify the numbers, and
propose opportunities and stories for approval.
```

The `alpha-radar` skills load on their own from that phrasing. `/alpha-opportunities`
invokes the analyst pass directly.

## What you can and cannot do

**Can** — read every table and view, run SQL, fetch post screenshots, search
full text, cross-check claims against DefiLlama and public protocol endpoints.

**Cannot** — write. Datasette is read-only, which is deliberate: proposals are
handed to an admin as a JSON block, and the admin runs the writer. Nothing
reaches `v_opportunities` or the graph without that step.

## The views

| view | what |
|---|---|
| `v_unreviewed` | the queue — ranked, unreviewed first |
| `v_proposed` | awaiting admin approval |
| `v_opportunities` | approved and live |
| `v_stories` | theses connecting several posts |
| `v_shared_subjects` | accounts independently landing on the same subject |
| `/graph` | the social graph, rendered |

`rank` is a reading order, not a verdict. It is a deterministic score that has
never read the post — high rank with no substance and low rank with real signal
both happen, which is why a human reads before proposing.
