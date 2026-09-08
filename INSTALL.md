# Using alpha-radar as a reviewer

No checkout needed — the skills read the Datasette instance over HTTP.

## Install

```
/plugin marketplace add elitraOS/alpha-radar
/plugin install alpha-radar@alpha-radar
```

Private repo, so GitHub access first (`gh auth login`).

## Point it at the data

```
Use these credentials:
  username: alpha
  password: <ask>
against the Datasette instance at https://<host>
```

The skills load from that phrasing. `/post-notes` runs a note pass by hand.

## Read-only, by design

You can read every table and view, run SQL, and fetch screenshots and the
markdown notes. You cannot write: Datasette is read-only and the note writer
runs on the server.

## Where to look

| | what |
|---|---|
| `/index/v_post` | **one post, everything** — identity, provenance, metrics, labels, entities (nested by type), quantities, relations, narrative |
| `/index/v_notes` | scan the analysed posts — claim, actionability, confidence, flags |
| `/index/v_note_backlog` | captured but not yet analysed |
| `/index/v_quality_flags` | how often the classifier got it wrong |
| `/index/v_entity_cooccurrence` | which entities travel together — `distinct_sources ≥ 2` is corroboration, 1 is an echo |
| `/index/v_flow_by_token` | money by token, `stated=1` only |
| `/graph` | the entity graph; toggle co-occurrence |
| `/notes/<date>/<id>.md` | the note as markdown |

Canned queries are on the database page.

## Two traps

- **`posted_at` is not sortable** (`…T13:27:20.000Z` vs `datetime('now')`).
  Use `posted_sortable` — but it is NULL until a post is noted, so ordering by
  it hides the backlog. `note_summary IS NULL` is the has-no-note test.
- **`evidence`, `categories` and `usd_magnitude` are the classifier's and they
  lie.** The note's own view is in `labels`; the classifier's mistake is in
  `quality_flags`.
