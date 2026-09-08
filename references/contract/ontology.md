# Ontology — `post-note/v2`

GENERATED from `lib/vocab.py` by `alpha notes contract`. Do not edit;
edit the vocabulary and regenerate, or the validator and this file drift.

## Entity types

| type | canonical key | sub-fields |
|---|---|---|
| `tokens` | `$` + uppercase ticker | `symbol` `name` `kind` `chain` `contract` |
| `stocks` | `$` + uppercase ticker | `symbol` `name` `kind` `venue` `wrapper` |
| `protocols` | slug of official name | `name` `category` `chain` |
| `chains` | slug | `name` |
| `orgs` | slug | `name` |
| `people` | `@handle` lowercased, else slug | `handle` `name` `affiliation` |
| `contracts` | lowercase `0x…`, or `chain:0x…` | `address` `kind` `label` `chain` |
| `places` | slug | `name` |

## Entity Roles (12)

`actor` · `collateral` · `counterparty` · `issuer` · `mentioned` · `operator` · `quote` · `reward` · `source` · `subject` · `underlying` · `venue`

## Token Kinds (12)

`commodity-token` · `equity-token` · `governance` · `lrt` · `lst` · `meme` · `native` · `nft` · `points` · `rwa` · `stablecoin` · `unknown`

## Stock Kinds (6)

`adr` · `equity` · `etf` · `index` · `tokenized-equity` · `unknown`

## Protocol Categories (18)

`aggregator` · `analytics` · `bridge` · `cex` · `infra` · `l1` · `l2` · `launchpad` · `lending` · `oracle` · `perp-dex` · `restaking` · `rwa` · `spot-dex` · `stablecoin-issuer` · `unknown` · `wallet` · `yield`

## Contract Kinds (9)

`bridge` · `contract` · `eoa` · `multisig` · `pool` · `token` · `treasury` · `unknown` · `vault`

## Signal Types (33)

`acquisition` · `airdrop` · `delisting` · `depeg` · `deployment` · `engagement-bait` · `exploit` · `flow` · `funding` · `governance` · `incentive` · `insolvency` · `integration` · `launch` · `liquidation` · `listing` · `logistics` · `macro` · `marketing` · `methodology` · `metric` · `narrative` · `off-topic` · `outage` · `partnership` · `personnel` · `position` · `regulatory` · `risk` · `rumor` · `technical` · `unlock` · `yield`

## Confidence (3)

`high` · `low` · `medium`

## Actionability (4)

`act` · `archive` · `verify` · `watch`

## Stance (5)

`bearish` · `bullish` · `defensive` · `neutral` · `risk-warning`

## Horizon (5)

`days` · `hours` · `now` · `structural` · `weeks`

## Evidence Basis (9)

`chain-data` · `defillama` · `explorer` · `none` · `post-text` · `price-feed` · `protocol-api` · `screenshot` · `third-party-post`

## Quality Flags (21)

`emissions-unsplit` · `empty-categories` · `engagement-instruction` · `first-party-as-onchain` · `first-party-claim` · `image-only-claim` · `missing-parent` · `no-denominator` · `no-liquidation-level` · `no-tvl-floor` · `notional-as-profit` · `paid-or-affiliated` · `price-target` · `reach-trap` · `roe-framing` · `scale-word-dropped` · `self-quote-cluster` · `self-reported` · `thread-split` · `unnamed-chain` · `unreconciled-numbers`

## Account Types (10)

`aggregator` · `analyst` · `analytics` · `educator` · `founder` · `news-wire` · `promoter` · `protocol` · `trader` · `unknown`

## Quantity Kinds (33)

`airdrop_value` · `apy_base` · `apy_reward` · `apy_total` · `count` · `deposit` · `entry_price` · `fees` · `headroom_pct` · `hold_duration_h` · `holders` · `leverage` · `liquidation_price` · `ltv` · `margin` · `mark_price` · `market_cap` · `notional` · `open_interest` · `percent` · `pnl_realized` · `pnl_unrealized` · `raise` · `revenue` · `size_tokens` · `supply` · `tvl` · `unlock_value` · `usd` · `utilization` · `valuation` · `volume` · `withdrawal`

## Units (8)

`USD` · `bps` · `count` · `days` · `hours` · `pct` · `tokens` · `x`

## Link Kinds (7)

`contradicts` · `corroborates` · `follows_up` · `quotes` · `same_cluster` · `thread_body` · `thread_head`

## edge_type_map

Which entity types may sit on each side. `*` is any; `literal:` marks a
non-entity object (a date, a vector name, a quoted phrase).

| predicate | subject | object |
|---|---|---|
| `deploys_on` | protocols | chains |
| `issues_token` | protocols|orgs | tokens |
| `acquired` | orgs | orgs|protocols |
| `invested_in` | orgs|people | orgs|protocols |
| `integrates_with` | protocols | protocols |
| `governs` | tokens | protocols |
| `competes_with` | protocols | protocols |
| `employs` | orgs|protocols | people |
| `founded` | people | orgs|protocols |
| `depends_on` | protocols | protocols |
| `forks` | protocols | protocols |
| `curates` | orgs|protocols | protocols |
| `audits` | orgs | protocols |
| `oracle_for` | protocols | protocols |
| `custodies` | orgs|protocols | tokens |
| `bridges_to` | chains | chains |
| `expands_to` | protocols|orgs | places |
| `long` | contracts|people | tokens |
| `short` | contracts|people | tokens |
| `holds` | contracts|people | tokens |
| `bought` | contracts|people | tokens |
| `sold` | contracts|people | tokens |
| `deposited_into` | contracts|people | protocols |
| `withdrew_from` | contracts|people | protocols |
| `trades_on` | contracts|people | protocols |
| `provides_liquidity_to` | contracts|people | protocols |
| `borrowed_from` | contracts|people | protocols |
| `collateralized_by` | tokens | tokens |
| `liquidated_on` | contracts|people | protocols |
| `funded_via` | contracts|people | protocols |
| `exploited` | people|orgs | protocols |
| `exploited_via` | protocols | literal:vector |
| `listed_on` | tokens | orgs|protocols |
| `delisted_from` | tokens | orgs|protocols |
| `partnered_with` | orgs|protocols | orgs|protocols |
| `unlocks_on` | tokens | literal:date |
| `airdrops_to` | protocols | people|contracts |
| `offers_yield` | protocols | tokens |
| `paused` | protocols | literal |
| `depegged_from` | tokens | tokens|literal |
| `ranks` | orgs | protocols |
| `targets` | orgs|protocols | orgs|places|literal |
| `canonical_contract` | tokens | contracts |
| `claims` | people|orgs|protocols | * |
| `disputes` | people|orgs|protocols | * |
| `corroborates` | people|orgs|protocols | * |
| `contradicts` | people|orgs|protocols | * |
| `verified_against` | * | orgs|protocols|literal |
| `mentions` | * | * |
