---
type: map
title: Follow graph
seeds: 4
candidates: 7
updated: 2026-09-04
---

# Follow graph

Co-following overlap across 4 seed accounts: @0xKarim, @econoar, @rektmando, @revertfinance.

Following is a standing endorsement, so overlap is a much cleaner
discovery signal than mentions. An account followed by many seeds is
worth adding to the source list before anyone reads a single post.

`promo` tags are bio-based and mean *exclude* — signal-seller
language. They are flagged, not filtered, because the bio heuristic
is crude and you should eyeball it.

```mermaid
graph LR
    0xKarim(["@0xKarim"]):::seed
    econoar(["@econoar"]):::seed
    rektmando(["@rektmando"]):::seed
    revertfinance(["@revertfinance"]):::seed
    c_hasufl["@hasufl<br/>3/4"]:::cand
    0xKarim --> c_hasufl
    econoar --> c_hasufl
    revertfinance --> c_hasufl
    c_josephdelong["@josephdelong<br/>3/4"]:::firstparty
    0xKarim --> c_josephdelong
    econoar --> c_josephdelong
    revertfinance --> c_josephdelong
    c_NitishKumar["@NitishKumar<br/>3/4"]:::cand
    0xKarim --> c_NitishKumar
    econoar --> c_NitishKumar
    rektmando --> c_NitishKumar
    c_ShahBalen["@ShahBalen<br/>3/4"]:::cand
    0xKarim --> c_ShahBalen
    econoar --> c_ShahBalen
    rektmando --> c_ShahBalen
    c_sassal0x["@sassal0x<br/>2/4"]:::firstparty
    0xKarim --> c_sassal0x
    econoar --> c_sassal0x
    c_fern["@fern<br/>2/4"]:::firstparty
    0xKarim --> c_fern
    econoar --> c_fern
    c_cobie["@cobie<br/>2/4"]:::cand
    0xKarim --> c_cobie
    econoar --> c_cobie
    classDef seed fill:#1f3a5d,stroke:#3d7ab8,color:#fff
    classDef firstparty fill:#0b5d3b,stroke:#0f8a58,color:#fff
    classDef cand fill:#333,stroke:#666,color:#ccc
    classDef promo fill:#5d1f1f,stroke:#a33,color:#fff
```

## Candidates by overlap

| Account | Seeds | Tags | Bio | New? |
|---|---|---|---|---|
| @hasufl | 3/4 | — | running ethereum products @ flashbots advisor @ lido, steakhouse | new |
| @josephdelong | 3/4 | first-party | CEO  @colossuspay , prev CTO  @sushiswap ,  @ethereum  Core Dev  @Cons | new |
| @NitishKumar | 3/4 | — |  | new |
| @ShahBalen | 3/4 | — |  | new |
| @sassal0x | 2/4 | first-party, investor | Independent Ethereum educator, angel investor and advisor. Founder of  | new |
| @fern | 2/4 | first-party | Now: Head of Product, Defi  @Robinhoodcrypto  Past: Co-founder  @proof | new |
| @cobie | 2/4 | — | @echodotxyz   @coinbase   @uponlytv | new |

## Suggested query block

Paste into `config/queries.yaml` as a tier-3 query. Author sets
outperform every keyword list in this pipeline.

```yaml
  - name: cofollowed-core
    tier: 3
    min_faves: 0
    q: '(from:hasufl OR from:josephdelong OR from:NitishKumar OR from:ShahBalen OR from:sassal0x OR from:fern OR from:cobie) -filter:replies'
```
