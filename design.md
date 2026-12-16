# soup++: Full Design Document

**Working title.** Version 1.2, December 2026 (v1.0 and v1.1 audited; see Appendices G and H). Status: design complete, implementation not started.
**Companion artifact:** the executable specification `soup++ spec` (code canvas), a single stdlib-only Python module containing every deterministic core of this design plus a 97-test verification suite. Every claim in this document that can be computed, parsed, or executed is verified there; sections cite the verifying tests. Run `python3 soup_pp_spec.py` (tests), `--report` (model tables), `--json` (structured model data), `--bench` (benchmarks), `--mutants` (mutation gate).
**Sibling artifact:** "Soup.io (2007-2020): Feature Specification and Historical Research" (research canvas) documents the historical evidence base; this document builds on it and cites it as [Research].

---

## 1. Introduction

### 1.1 Purpose

Design a rebuild of soup.io whose first duty is to please the surviving soup community, not to grow a new one. This document is written to be handed to implementers: every feature has acceptance criteria, every algorithm has a tested specification, every infrastructure number is computed from a stated model, and every decision traces back to a documented failure or success of the original service.

### 1.2 Verification method

Determinism is enforced by the executable spec, not by prose. Three modes:

| Mode | Command | Purpose |
|---|---|---|
| Tests | `python3 soup_pp_spec.py` | 97 unit + integration tests over every deterministic core |
| Report | `python3 soup_pp_spec.py --report` | Reproduce all capacity, storage, and cost tables in this doc |
| Bench | `python3 soup_pp_spec.py --bench` | Reproduce the pagination, DOM, and chain benchmarks |
| Mutants | `python3 soup_pp_spec.py --mutants` | Mutation gate: apply the 13 mutants, require every one to be killed |
| JSON | `python3 soup_pp_spec.py --json` | Machine-readable model tables (`report_data`), consumed by the audit harness and future tooling |

The model scenarios are defined exactly once in the spec (`SCENARIOS`) and every table, the JSON mode, and the document audit harness render from the same structured output (`report_data`), so a scenario cannot silently diverge between document and model. A document generator (`generate_doc.py`) rewrites the computed regions of this document (the 11.2 cost table, Appendix A, the Appendix C census, the Appendix G mutant table) from that same output; `generate_doc.py --check` fails on drift and runs as a local gate.

Determinism is additionally enforced by three audit instruments (Appendices G and H): **mutation testing** (13 targeted mutants of the spec must each be killed by the suite; the gate is executable as `--mutants`, and it stands at 13/13, with every kill attributed to a domain test), **coverage measurement** (96.2% of 1074 AST-executable lines; the remainder is CLI dispatch and the gate-only skip branch, exercised by the audit harness via subprocess), and a **document audit script** (Appendix H) that checks every headline figure, cost-breakdown sum, cross-reference, test census, and appendix against the live spec output on every run.

The suite earned its keep twice over. During drafting it caught: (a) an off-by-one in the keyset cursor that silently dropped one post per page boundary, (b) a contradiction in soup.io's own API documentation (its tag example violates its tag rule, see 7.4), and (c) a storage model overflow showing single-box backups break at about 250k users, which changed the backup design (10.1). During the v1.0 audit it caught: (d) the downsouper importer emitting contract-violating bodies for link/video/audio posts, (e) the DDL validator ignoring all 15 column-level foreign keys, and (f) an anonymous viewer being allowed to "repost". During the v1.2 audit (Appendix H) it caught an unpriced backup layer, a topology/cost contradiction, an unimplementable mutation gate, and importer holes. Each fix is regression-pinned by a test.

### 1.3 Scope

In: the full MVP product, data architecture, algorithms, API, infrastructure, durability, moderation, migration, cost, and governance. Out: the late soup.io "TV" features (per community request), per-service lifestream connectors for dead services, and any growth-oriented feature.

---

## 2. Evidence base: what soup was, and how it died

### 2.1 What the community loved ([Research])

One dark, minimal, endlessly scrolling personal stream ("your soup"); one-click reposts with visible attribution ("reposted from X via Y"); reactions as expandable mini-comments under posts; groups as shared homes; tags; post-by-email; the black-and-pink KISS aesthetic; a German/Austrian/Dutch/Polish scene with its own visual language. Soup's team blog confirms endless scrolling was the signature: they stress-tested it past 1,000,000 pixels of posts in 2007 ([kitchen.soup.io](https://web.archive.org/web/20071018162726/http://kitchen.soup.io:80/)), and [Trending Topics](https://www.trendingtopics.eu/soup-io-ein-kapitel-oesterreichischer-startup-geschichte-geht-zu-ende/) credits soup with introducing endless scrolling to social media.

### 2.2 Failure modes and design responses

| # | Documented failure | Evidence | Design response (section) |
|---|---|---|---|
| F1 | Jan 2017 hardware failure; restored from a 2015 backup; all of 2016 lost; ~3 months offline | [Wikipedia](https://en.wikipedia.org/wiki/Soup.io); [r/de thread](https://www.reddit.com/r/de/comments/5qgdll/status_von_soupio/); [ikari memoir](https://ikari.pl/en/2020/07/31/soup-is-dead-long-live-the-soup/) | Durability as product feature: PITR, second-provider backups, published restore drills, user export (10) |
| F2 | Old Ruby on Rails codebase, "slow and unstable"; by 2020 "too complex to maintain and to hand over" | [opensoup README](https://github.com/soup/opensoup); [HN shutdown thread](https://news.ycombinator.com/item?id=23804496) | One boring modular monolith; quarterly dependency updates as policy (9.2, 13.4) |
| F3 | ~EUR 10,000/month costs vs ~EUR 1,500 revenue; complexity, not traffic, drove cost | [HN](https://news.ycombinator.com/item?id=23804496); [Trending Topics](https://www.trendingtopics.eu/soup-io-ein-kapitel-oesterreichischer-startup-geschichte-geht-zu-ende/) | Computed cost ceiling: EUR 32/month at year-1 scale, EUR 186/month at soup peak (11) |
| F4 | Official export broke on large accounts in the final days | [ikari memoir](https://ikari.pl/en/2020/07/31/soup-is-dead-long-live-the-soup/) | Export is an MVP feature, load-tested at 20 GiB (4.11, 13.3) |
| F5 | Spambots owned the "everyone" firehose; near-zero signup friction | [HN](https://news.ycombinator.com/item?id=23804496) | Invite-only registration, no firehose, report queue (4.10) |
| F6 | 2020 monetization backlash: ads disguised as native posts, adblock-shaming, ~EUR 250 premium | [HN](https://news.ycombinator.com/item?id=23804496) | No native ads ever; patron perks never gate reliability (15.2) |
| F7 | Endless scroll ate 1 GB of RAM in Firefox at 1M pixels (2007) | [kitchen.soup.io](https://web.archive.org/web/20071018162726/http://kitchen.soup.io:80/) | Virtualized windowing: 645,030 DOM nodes shrink to 1,800 (5.2, verified) |
| F8 | GDPR compliance cited among shutdown cost drivers | [rip.so](https://rip.so/soup-io.html) | EU hosting, data minimization, export/delete as API calls (15.3) |

---

## 3. Goals, non-goals, principles

**Goals.** A returning exile recreates their soup in an afternoon and feels at home. The repost/react attribution loop works exactly as before. The service runs on volunteer maintenance and a computed budget: EUR 387/year at year-1 scale, under EUR 2,300/year at soup peak (11.2). No user ever loses data: not the platform (F1), not on exit (F4).

**Non-goals.** Growth, algorithmic feeds, ad revenue, general-purpose social networking, becoming an aggregator (the 2012 Soup.me mistake), the TV features.

**Principles.** P1 Attribution is the product. P2 Groups are homes. P3 Data durability is a community promise, not plumbing. P4 Boring technology, radical cost discipline. P5 The community governs; no single owner can switch it off on 10 days' notice. P6 Every deterministic behavior in the product has a test in the spec suite.

---

## 4. Product specification

### 4.1 Objects and vocabulary

| Object | Definition |
|---|---|
| Soup | One stream at `username.soup.io` (or a group). Fields: slug (1-35 chars, schema CHECK), title, HTML description, avatar, skin, privacy default, language |
| Post | Typed content unit; all types share tags, privacy, nsfw flag, timestamps, and repost/reaction references |
| Repost | A copy of a post in your soup, one click, no edit step, attribution preserved |
| Reaction | A text post attached to another post, rendered as a collapsible tab under it |
| Group | A soup with multiple members (roles: owner, admin, approved) |
| Follow | User-to-soup edge; "My stream" is the merged feed of followed soups |
| Everyone / friends / stealth | Post and soup privacy levels; "friends" = the people the author follows |

### 4.2 Post types (contract, verified: `PostContractTests`, `ApiExampleTests`)

All nine soup types are kept in the schema; seven ship at MVP (reviews and events deferred, [Research] shows they were barely used). The contract table is executable (`POST_TYPES`, `validate_post`):

| Type | Fields (JSONB body) | Required | Launch |
|---|---|---|---|
| regular | title, body, source | - | MVP |
| link | url, caption, description | - | MVP |
| quote | quote, source | - | MVP |
| image | url or file, description, source | one of url, file | MVP |
| video | url or embed_code or file, description | one of | MVP |
| file | url or file, description | one of | MVP |
| audio | file, description, source | file | MVP |
| review | title, review, rating (int 0-5), url, file | rating bounds enforced | phase 2 |
| event | title, location, description, start_date, end_date (RFC 2822), url, file | RFC 2822 enforced | phase 2 |

Upload limit: 10,485,760 bytes, soup parity (the original exposed exactly this as a per-blog feature flag; verified `test_upload_limit_parity`).

### 4.3 Repost (F-RP)

**Spec.** Reposting is one click on any visible post; it requires an authenticated account (audit fix: the v1.0 spec let anonymous viewers "repost"); there is no edit stage; the copy appears in your stream immediately. The copy stores `reposted_via_id` (the post you reposted) and `origin_id` (the original post). Reposting a soup-hosted file links to the original post rather than re-hosting the asset. Only `everyone` posts can be reposted (soup parity).

**Acceptance criteria.**
1. AC1 The attribution line renders "reposted from {direct}" for a 1-hop repost, "reposted from {direct} via {origin}" for 2 hops, and "reposted from {direct} via {origin} (+n hops)" beyond that, with the full chain in the API (verified: `AttributionTests`, including the real parkaboy -> kundel -> ikari chain from the [downsouper README](https://github.com/ikari-pl/downsouper)).
2. AC2 Chains are integrity-checked: cycles and broken links raise errors, never render silently (`test_cycle_detected`, `test_broken_chain_detected`).
3. AC3 The denormalized `origin_id` always equals the walked chain origin (verified in SQL, `test_repost_chain_cte`).

### 4.4 React (F-RT)

A reaction is a `regular` post with `reacts_to_post_id` set (schema constraint `posts_reaction_is_text` enforces the type). It renders as a collapsible tab under the original, visible to anyone who can see the original. Conceived by soup in 2007 as "something like comments" ([kitchen](https://web.archive.org/web/20071018162726/http://kitchen.soup.io:80/)). Verified: `test_reaction_integrity`.

### 4.5 Follow and My stream (F-FW)

Following a soup adds its `everyone` posts to your stream, merged in `(created_at, id)` descending order, paginated by cursor (7.1). Friends-privacy posts appear only if the author follows you (4.6). No algorithmic ordering exists anywhere; recency is the only sort.

### 4.6 Privacy model (verified: `PrivacyTests.test_matrix`)

| Soup privacy | Post privacy | Anonymous | Author | Author-followed viewer | Other viewers |
|---|---|---|---|---|---|
| everyone | everyone | visible | visible | visible | visible |
| everyone | friends | hidden | visible | visible | hidden |
| everyone | stealth | hidden | visible | hidden | hidden |
| stealth | any | hidden | visible | hidden | hidden |

Rules: soup-level privacy gates everything (a stealth soup is invisible except to its owner). "Friends" means the people the author follows, matching soup's semantics. Repost requires `everyone` (`can_repost`, verified). Groups add role checks: `open` groups join freely, `approval` requires admin approval, `invite` requires an invite; only members see member-only groups; posting requires the `approved` role or above (mirrors the official [soup API group spec](https://github.com/soup/clients/blob/master/v1.1/README.md)).

### 4.7 Discovery (F-DI)

Groups directory and tag pages (GIN-indexed), per-soup full-text search, and a community-moderated "soup of the day". The raw global firehose is deliberately not rebuilt (F5). URL filter parameters keep soup parity and are part of the contract: `?type=`, `?date=YYYY-MM-DD`, `?search=`, combinable with `&` ([official FAQ, 2008](https://web.archive.org/web/20080921182854/http://faq.soup.io/)).

### 4.8 Posting inputs (F-IN)

1. **Web editor:** per-type forms, bold/italic/link/HTML, pencil-button edit after posting (soup behavior, [Research]).
2. **Bookmarklet** ("soup it"): grabs page URL, selection, image, or embed.
3. **Post-by-email:** unique regenerable secret address per soup; deterministic classification (7.3); oversize attachments rejected at 10 MiB.
4. **API v1** (8), **mobile apps** (phase 3).

### 4.9 Customization (F-CU)

Four preset skins plus per-soup custom CSS (sanitized server-side, scoped to the soup page), background image, HTML description (the community's hack-together menu), avatar, EN/DE interface. Free custom domain mapping (CNAME), soup parity.

### 4.10 Moderation (F-MO)

Invite-code registration (seeded through r/soup, Loforo, the IRC/Discord remnants); report reasons fixed to spam, nsfw-unflagged, harassment, other (schema CHECK); group admins and site moderators work a queue; per-IP and per-account rate limits; `rel=nofollow` on all outbound links; NSFW toggle honored in every feed; signup heuristics flag default-skin, zero-post, mass-follow accounts. Rationale: soup's spam was a registration-friction failure (F5, [HN](https://news.ycombinator.com/item?id=23804496)).

### 4.11 Import and export (F-IE)

- **Import:** downsouper JSON as the canonical community format (it was built for exactly this migration and Loforo already accepts it); RSS/Atom feeds; bookmarklet. The importer refuses unmappable posts rather than dropping them silently (verified: `test_refuses_unknown_kind`), preserves the attribution chain (`origin_author`, `direct_author`, verified against the real README fixtures) and the reaction target (`reacts_to_permalink`, verified: `test_reaction_target_preserved`), and produces contract-valid bodies for every mapped kind, image through event (verified: `test_all_kinds_satisfy_contracts`, all nine kinds; this test exists because the v1.0 importer silently violated the post contracts for link/video/audio, see Appendix G). Media kinds whose source is missing are refused, never mapped to an invalid body (verified: `test_missing_media_refused`). The migration pipeline runs the importer in report mode (`import_downsouper_report`): it never aborts a dump, records every refusal with a reason, and counts posts by type for the user-acknowledged import report (14.3, verified: `test_import_report_mode`).
- **Export:** one click produces a streamable zip: full JSON (posts, chains, reactions, tags) plus original-resolution media. Sizing is computed, not guessed: a heavy 21.5k-post soup exports 7.60 GiB in 2.6 minutes at 50 MB/s modelled (the real full-res outlier was 19 GiB, about 6.5 minutes); verified: `ExportTests`. Export is free for everyone, forever (F4, F6).

---

## 5. UX specification

### 5.1 Information architecture

Pages: my stream, my soup, soup view (with `?type/?date/?search` filters), group directory, tag page, post permalink, settings (skin, CSS, privacy, email address, import, export, invite codes), moderation queue. Navigation mirrors the original: stream, friends, groups.

### 5.2 Endless scroll, windowed (F-ES)

The signature feature, fixed. The client keeps at most `keep_pages=3` pages of `page_size=20` posts in the DOM; scrolling forward evicts exactly one page (verified: `WindowingTests`, invariant-tested). Effect, benchmarked on the heavy-user profile (21,501 posts, ~30 DOM nodes per post):

| Approach | DOM nodes after full scroll |
|---|---|
| Unwindowed (soup 2007 behavior) | 645,030 |
| Windowed (keep 3 pages) | 1,800 (0.28%) |

That is the F7 fix: the same scroll that pushed Firefox past 1 GB in 2007 now holds a constant-size window. Pages load via cursor (`since=`), exactly the original `/since/` model, so deep-linking and back-button position restore work.

### 5.3 Aesthetic direction

Black background, thin pink accent, generous whitespace, system font stack with a display face for titles, no rounded-corner card chrome. The four presets: black-pink (default), paper, terminal, polaroid. Custom CSS is a first-class escape hatch, as in the original.

### 5.4 i18n and accessibility

EN/DE at launch (schema CHECK enforces the enum, matching soup's language toggle). Full keyboard operation, `prefers-reduced-motion` disables auto-scroll loading, alt-text fields on image posts, WCAG AA contrast on all presets. NSFW media renders as a click-to-reveal placeholder regardless of toggle state.

---

## 6. Data architecture

### 6.1 Entity-relationship model

```mermaid
erDiagram
    users ||--o{ soups : owns
    users ||--o{ memberships : "has role in"
    users ||--o{ follows : "follows soups"
    users ||--o{ invite_codes : creates
    users ||--o{ reports : files
    soups ||--o{ memberships : "has members"
    soups ||--o{ follows : "followed by"
    soups ||--o{ posts : contains
    soups ||--o{ imports : pulls
    soups ||--o{ email_addresses : "receives mail at"
    posts ||--o{ assets : "media files"
    posts ||--o{ reports : "reported via"
    posts ||--o{ posts : "reposted_via, origin, reacts_to"
```

### 6.2 Canonical schema

The canonical PostgreSQL 16 DDL is maintained inside the spec module (`POSTGRES_DDL`) so it is machine-validated on every test run: `validate_ddl` checks that every foreign key, both constraint-style and column-level `REFERENCES` (all 15 of the latter were silently unchecked before the audit, Appendix G), targets an existing table and column, and that every simple index references existing columns (verified: `test_ddl_consistency` plus the broken-DDL tests); a required-index test pins the nine load-bearing indexes by name; and a mirror-drift test asserts the SQLite integration schema cannot diverge from the canonical DDL (`test_mirror_cannot_drift`): the mirror covers all ten tables with identical column lists, and every mirror index exists in the canonical DDL (only the two GIN indexes are PostgreSQL-only). Key decisions encoded in it:

1. **One `posts` table, polymorphic by `type` + `body JSONB`**, not per-type tables. This is the lesson from opensoup's own migrations, which merged `ImagePost` into `Post.type` mid-project ([opensoup models](https://github.com/soup/opensoup/blob/master/tumblelog/models.py)).
2. **Repost references are two columns**, `origin_id` and `reposted_via_id`, both self-FKs, with the CHECK `origin_id IS NULL OR reposted_via_id IS NOT NULL`; reactions are `reacts_to_post_id` constrained to `regular` type.
3. **Privacy and NSFW are columns, not flags in JSON**, so every feed query filters them in SQL.
4. **Soft deletes** (`deleted_at`) everywhere; purge is a 30-day batch job.
5. **Keyset index** `posts (soup_id, created_at DESC, id DESC)` serves every soup feed; partial indexes serve repost chains and the follow feed; GIN indexes serve tags and full-text search.

### 6.3 Integrity invariants (each verified by a test)

| Invariant | Enforcement | Test |
|---|---|---|
| Post bodies satisfy their type contract | app-level `validate_post` + API 422 | `PostContractTests` |
| Repost chains are acyclic and complete | walk raises on cycle/broken link | `test_cycle_detected`, `test_broken_chain_detected` |
| `origin_id` equals walked origin | recursive CTE check | `test_repost_chain_cte` |
| Reactions are text posts | schema CHECK | `test_reaction_integrity` |
| Rating 0-5, event dates RFC 2822 | contract validation | `test_review_rating_bounds`, `test_event_rfc2822` |
| Uploads within 10 MiB | schema CHECK + email classifier | `test_oversize_attachment_rejected` |
| Soup slugs are 1-35 chars; import interval floor 15 min | schema CHECKs in DDL and mirror | `test_slug_and_interval_constraints_pinned` |
| Feed pagination: no duplicates, no gaps | keyset walk | `FeedPaginationTests`, `test_feed_keyset_no_dup_no_gap` |

---

## 7. Core algorithms (all executable in the spec module)

### 7.1 Keyset pagination (the `/since/` model, corrected)

Feed pages are selected with `WHERE (created_at, id) < (cursor) ORDER BY created_at DESC, id DESC LIMIT n`, the direct descendant of soup's `/since/{id}` chunks. The cursor is base64url of `(created_at, id)` (verified codec: `CursorTests`).

**Why keyset and not OFFSET**, benchmarked (200k posts, page size 20, best-of-15; the same reference run as Appendix B, so the two tables cannot diverge; timings are machine-dependent, the invariant is the constant keyset column):

| Depth (pages) | OFFSET (ms) | Keyset (ms) |
|---|---|---|
| 0 | 0.005 | 0.006 |
| 1,000 | 0.369 | 0.006 |
| 5,000 | 2.025 | 0.006 |
| 9,900 | 4.034 | 0.006 |

Keyset is O(1) in depth; OFFSET degrades linearly and would dominate render time exactly where soup's heaviest users live: at the bottom of 1,076-page streams (21,501 posts at page size 20). The stability guarantee (new posts arriving while you scroll never duplicate or displace what you see) is proven by `test_stable_under_concurrent_newer_inserts`, the test that caught the boundary-skipping off-by-one during drafting.

### 7.2 Attribution chain resolution

Chains are walked from `reposted_via_id` to origin (recursive CTE in SQL, `attribution_chain` in the spec), rendered per 4.3-AC1, and integrity-checked per 6.3. Cost at chain depth 20: 0.016 ms in the reference `--bench` run (Appendix B), so no denormalization beyond `origin_id` is needed.

### 7.3 Post-by-email classification (F-IN, deterministic)

Precedence is fixed and test-enforced (`EmailClassifierTests`, 10 cases), implementing the [official 2008 FAQ rules](https://web.archive.org/web/20080921182854/http://faq.soup.io/):

| # | Condition | Result |
|---|---|---|
| 0 | Any attachment over 10 MiB | reject with error |
| 1 | Image attachment(s) | one image post per image; subject becomes description |
| 2 | Other attachment(s) | one audio post per audio file (mp3 shows the player widget), else one file post per file |
| 3 | Subject starts with "quote from" | quote post; attribution = rest of subject; quote = body |
| 4 | Bare video-site link (YouTube, Vimeo, ...) | video post; subject = description |
| 5 | Any other bare http(s) link | link post; subject = caption; rest = description |
| 6 | Fallback | text post; subject = title |

The secret address is regenerable; possession allows posting but not login or deletion, matching the FAQ's security model.

### 7.4 Tag parsing (a documented contradiction, resolved)

The official API doc states "tags are either separated by white-space or comma; a mixture of both is not supported", yet its own link-post example uses `"first tag, second tag"`, multi-word comma-separated tags. The executable spec surfaced this contradiction. soup++ resolves it with **comma precedence**: if the string contains a comma, commas separate tags and tags may contain spaces; otherwise whitespace separates single-word tags (verified: `TagParsingTests`).

### 7.5 Feed assembly and privacy filtering

All feed queries filter `deleted_at IS NULL`, apply the NSFW toggle, and apply privacy in SQL: `everyone` posts are public; `friends` posts use a semi-join against the author's follows; `stealth` soups are excluded unless the viewer is the owner. The matrix in 4.6 is the executable oracle.

### 7.6 Media pipeline

Uploads stream to S3-compatible object storage (content-hash keys, no overwrite), an async worker generates resize variants (640px feed, 1080px lightbox), originals are never modified or re-compressed, and the CDN serves everything. The database stores only metadata (`assets` table). Deletes are soft; object purge follows the 30-day batch.

---

## 8. API specification (v1)

OAuth 2.0 authorization code + PKCE for apps; session cookie for the web client; the same endpoints serve both. JSON everywhere; errors use RFC 9457 problem details. Rate limit: 60 requests/minute/token, 429 with `Retry-After` (soup returned 403 on rate limits; we use the standard code). All example bodies in this section are contract-verified (`ApiExampleTests`).

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/me` | current user, soups, groups (soup `/authenticate` parity) |
| GET | `/t/{slug}?since={cursor}` | soup feed page (HTML or JSON by Accept) |
| POST | `/api/v1/posts` | create post (type, body, tags, privacy, nsfw) |
| POST | `/api/v1/posts/{id}/repost` | repost to a soup you can post to |
| POST | `/api/v1/posts/{id}/react` | reaction (regular body) |
| DELETE | `/api/v1/posts/{id}` | soft delete own post |
| GET | `/api/v1/soups/{slug}/tags` | tag list (API parity) |
| POST | `/api/v1/groups` | create group (name, privacy: open/approval/invite) |
| PUT/DELETE | `/api/v1/groups/{id}/membership` | join / leave |
| GET | `/api/v1/groups?search=` | search groups |
| POST | `/api/v1/imports` | add RSS/Atom feed to a soup |
| POST | `/api/v1/exports` | start export job; `GET /api/v1/exports/{id}` for status + download URL |
| POST | `/api/v1/account/delete` | GDPR erasure (15.3) |

Compatibility note: the original API v1.1 surface (posting, groups, tags) maps 1:1 onto these endpoints; the soup community's old tooling (Chrome/Firefox extensions) could be ported trivially.

---

## 9. Architecture and technology choice

### 9.1 Constraint analysis first (verified: `TrafficModelTests`, report mode)

| Scenario | Avg rps | Peak rps (x10) | Capacity | Headroom |
|---|---|---|---|---|
| year-1 (10k users, 150k visits/mo) | 0.69 | 6.94 | 80 (4 workers) | x11.5 |
| soup peak (70k active, 1M visits/mo) | 5.79 | 57.87 | 320 (16 workers) | x5.5 |
| 10x soup peak | 57.87 | 578.7 | 320 | x0.55, scale-out trigger |

At its cultural peak soup needed less than 60 requests/second. **Traffic never killed soup; complexity and data loss did (F1-F3).** The stack is therefore chosen for maintainability and durability, with a documented scale-out path (add app VMs behind the CDN; Postgres read replica) that is not needed until 10x soup peak.

### 9.2 Language and framework: Python 3.12 + Django 5

Decision: **Django 5.x**, server-rendered templates plus htmx for scroll/reactions/repost, gunicorn workers behind nginx.

1. The binding constraint is maintainers in 2035, not request latency (9.1); Python has the largest volunteer pool, and the community's own prior rewrite attempt chose Django ([opensoup](https://github.com/soup/opensoup)), so there is heritage precedent.
2. Batteries included: ORM with migrations, admin (a free moderation back-office for the report queue), auth, forms, i18n (EN/DE), templates for the faithful server-rendered feel.
3. The workload is read-heavy and cacheable; Python behind gunicorn handles the 9.1 numbers with 11x headroom at year-1.
4. Dependency policy (the F2 cure): quarterly update ritual in CI, supported Python/framework versions only, an `SECURITY.md` with a contact, and a standing rule that any dependency unmaintained for 24 months gets replaced.

Alternatives, rejected with reasons:

| Option | Why not (for this project) |
|---|---|
| Ruby on Rails | Equally valid culturally (soup's own stack); the old-Rails rot trauma is a process failure, not the language's. Choose only if the founding team is Rails-native; the F2 cure is the update policy, either way |
| Elixir/Phoenix | Superb for feeds and real-time, but a much smaller volunteer pool; wrong trade when capacity is 11x over-provisioned |
| Go | Fast, but slower CRUD iteration and more boilerplate; performance is not the constraint |
| Node/TypeScript | Fine, but no advantage over Django here and a churning ecosystem (F2 risk) |

### 9.3 Frontend

Server-rendered HTML plus a ~500-line vanilla JS/htmx layer: windowed endless scroll (5.2), lightbox, reaction tabs, repost button, NSFW toggle, custom-CSS preview. No SPA, no build chain beyond one esbuild step. This is both faithful to soup's feel and cheap to maintain.

### 9.4 Database: PostgreSQL 16 (single source of truth)

Kind: **relational**, with JSONB for polymorphic post bodies. Rationale (all encoded in the DDL and tests, 6.2):

1. The core graph (users, soups, follows, memberships, posts with two self-references) is relational with graph-shaped queries; recursive CTEs handle chains at 0.016 ms (7.2), so no graph database.
2. Keyset pagination needs composite btree indexes; Postgres partial indexes keep the hot indexes small.
3. Full-text search (`?search=` parity) uses `to_tsvector` + GIN; no Elasticsearch, ever, at this scale.
4. Durability tooling (WAL archiving, PITR) is the F1 cure and is native to Postgres.

Supporting stores, each with a single job: **Redis** for page cache, rate limits, invite/session tokens; **S3-compatible object storage** (Cloudflare R2: zero egress, $0.015/GB-month, [pricing](https://developers.cloudflare.com/r2/pricing/)) for media; **Hetzner Storage Box** as the second-provider backup target (10.1). No other data stores; polyglot persistence is how F2 happens.

### 9.5 Deployment topology

```mermaid
flowchart LR
    browser["Browser"] --> cdn["Cloudflare CDN, cache + TLS"]
    cdn --> app["App VM: nginx, gunicorn, Django, Celery worker; Redis"]
    app --> pg["DB VM (co-located at year-1): PostgreSQL 16, PITR on"]
    app --> r2["Cloudflare R2: media objects"]
    pg --> box["Hetzner Storage Box: WAL + base backups, restic"]
    r2 --> box2["Storage Box: media sync, second copy"]
```

The Celery worker (imports, exports, media variants, mail) runs on the app VM at every scale the model prices; a dedicated worker VM is a documented scale-out option that would require re-pinning the cost table (11.2), not a silent topology change.

One Hetzner CX33 at year-1 (nginx, gunicorn, Celery worker, Redis, and PostgreSQL co-located), splitting to two CX43 at soup peak (app+worker VM and database VM), exactly what the cost model prices (11.2); the model's split flag is the single source of truth for topology. Blue-green deploys via a 20-line script; database migrations are expand-contract, never destructive on deploy. EU locations only (F8). All secrets in a single age-encrypted file in the private repo; no secrets in environment images.

### 9.6 Environments

Production, staging (same shape, synthetic data), and every contributor's laptop runs the full stack in docker-compose (Postgres, Redis, MinIO for R2 emulation). The spec module's SQLite integration tests run in CI in seconds as the innermost gate.

---

## 10. Durability and operations (the F1 response, non-negotiable)

### 10.1 Backup design

| Layer | Mechanism | Retention |
|---|---|---|
| Postgres | WAL archiving to Storage Box + daily base backup (pgBackRest) | PITR 14 days, base backups 90 days |
| Media (R2) | versioning on; nightly restic sync to Storage Box | 90 days |
| Storage Box | itself snapshot-capable; is a different failure domain than the cloud VMs | - |
| Second jurisdiction copy | quarterly export of a full restic snapshot to a second provider (another Storage Box account; a member-hosted NAS is the free fallback). Priced in the cost model as a second Storage Box of the same tier (11.2) | 1 year |

The model surfaced the scaling cliff: a single Storage Box fits backups only to about 20 TiB of media, which the model reaches at roughly 250k users (verified: `test_storagebox_shards_beyond_20tb`); beyond that the backup shards across multiple BX41 units, and at that size the second-jurisdiction copy moves to a proper object-storage target.

### 10.2 Restore runbook (timed, rehearsed)

1. Provision replacement VM from the runbook image (5 min).
2. Install pgBackRest, point at Storage Box repo (2 min).
3. `pgbackrest restore` latest base + replay WAL to chosen timestamp (10-40 min at soup-peak sizes).
4. Restore media from R2 versioning or Storage Box sync (parallel, hours at 20 TiB; minutes at year-1 sizes).
5. Repoint DNS, smoke-check feed, repost chain, and export endpoints (5 min).
6. Publish incident note (10.5).

### 10.3 Restore drill protocol

Quarterly, on staging, published to the community: execute 10.2 end to end, measure, and post the restore time and the diff between restored data and a random sample checksum. **A backup that has never been restored is a rumor**; soup's 2015-backup-restored-in-2017 is the canonical proof. The drill is also the mechanism that forces operational knowledge to exist outside one maintainer's head (risk R5).

### 10.4 SLOs and monitoring

Uptime 99.5% monthly (about 3.6h budget; soup's 2017 outage was ~3 months), feed p95 under 300 ms, export job start under 60 s. Monitoring: uptime probe on feed + export endpoints, Postgres replication/WAL lag, disk, queue depth, backup age alert at 26h. A weekly automated "can I restore and can I export" job turns red in the admin if either fails.

### 10.5 Incident communication

Any incident with expected downtime over 1 hour gets a public note within 24 hours; any shutdown decision requires 6 months notice and an export guarantee. This is the direct answer to soup's 10-days-notice deletion, the community's deepest scar ([ArchiveTeam](https://wiki.archiveteam.org/index.php/Soup.io)).

---

## 11. Capacity and cost model (all computed, `--report` reproduces)

### 11.1 Storage model

Seeded lognormal simulation (median 80 posts/user, sigma 1.5, cap 50k, seed 42; deterministic by test), anchored on the real heavy user (21.5k posts, 19 GiB full-res media, 48 MiB JSON):

| Users | Posts | p99 posts/user | Media | Postgres |
|---|---|---|---|---|
| 10,000 | 2,431,137 | 2,566 | 854.7 GiB | 9.3 GiB |
| 70,000 | 17,505,666 | 2,614 | 6.0 TiB | 66.8 GiB |
| 250,000 | 61,645,798 | 2,603 | 21.2 TiB | 235.2 GiB |

### 11.2 Monthly cost (EUR, excl. VAT, Dec 2026 prices)

Priced components: Hetzner CX33 EUR 8.99 / CX43 EUR 16.49 (incl. IPv4, [June 2026 price list](https://trackvps.com/hetzner-cloud-pricing)), Hetzner backups addon +20%, Cloudflare R2 $0.015/GB-month with free egress ([pricing](https://developers.cloudflare.com/r2/pricing/), converted at 0.92 EUR/USD, an assumption to re-check at budgeting), Hetzner Storage Box EUR 3.20-40.60 by tier ([Hetzner](https://www.hetzner.com/storage/storage-box/)) for the backup copy and a second box of the same tier for the second-jurisdiction copy (10.1; a member-hosted NAS is the free fallback, the model prices the paid case), and the domain at EUR 12/year amortised. Every component is shown; each breakdown sums exactly to its total (asserted by the document audit script).

<!-- soup-gen: cost-table -->
| Scenario | Total | Breakdown | EUR/user/mo | vs soup 2020 |
|---|---|---|---|---|
| year-1 (10k) | **32.28** | app 8.99, backups 1.80, R2 14.09, box 3.20, second-provider box 3.20, domain 1.00 | 0.0032 | 0.3% |
| soup peak (70k) | **185.60** | app+db 32.98, backups 6.60, R2 103.42, box 20.80, second-provider box 20.80, domain 1.00 | 0.0027 | 1.9% |
| stress (250k) | **557.81** | app+db 32.98, backups 6.60, R2 354.83, box 81.20, second-provider box 81.20, domain 1.00 | 0.0022 | 5.6% |
<!-- /soup-gen -->

**Reading:** soup.io spent about EUR 0.14 per active user per month and died of it; soup++ budgets EUR 0.003, a 44x reduction, with the same workload profile. The budget ceiling is enforced in practice by a cost alert at 150% of the modeled figure for the current user count, and by the association's books being public (15.1). The stress row shows where money goes at scale (media serving in R2, 64%), which is also the line item patron funding should reference. Since v1.2 the model prices the non-negotiable second-jurisdiction backup (10.1) instead of assuming donated infrastructure; the totals are pinned to the cent by `test_costs_pinned_exact`, and the second box by `test_second_backup_priced`.

---

## 12. Security and threat model

| Threat | Vector | Mitigation |
|---|---|---|
| Account takeover | credential stuffing, phishing | argon2id hashes, rate-limited login, session rotation, optional TOTP |
| XSS via user content | post bodies are HTML-editable (soup parity) | server-side allowlist sanitizer (post-2007 bleach-class), CSP with no inline script exceptions, custom CSS run through a property allowlist and served from a sandboxed origin |
| CSRF | all state-changing endpoints | SameSite=Lax + CSRF tokens on forms and htmx headers |
| Malicious uploads | media, files | mime sniffing, image re-encode for variants, 10 MiB cap, content-hash keys, no execute permissions on the bucket, AV scan optional |
| Spam/abuse | invites, follows, links | 4.10; invite graph gives accountability; nofollow kills SEO motive |
| Enumeration | secret email addresses | 128-bit secrets, regenerate on suspicion (FAQ parity), never render in public pages |
| Supply chain | F2 in disguise | dependabot + quarterly ritual, pinned hashes, minimal dependency count |
| Data breach | DB or bucket exposure | encrypted backups (restic, age), least-privilege DB users, no shared credentials, breach runbook with 72h notification (GDPR) |

---

## 13. Testing and verification strategy

### 13.1 The pyramid

1. **Executable spec (97 tests, about 1 s):** every deterministic core: post contracts, email classification, cursor codec, feed stability, attribution, privacy matrix, windowing, tag parsing, DDL consistency (including column-level FKs), mirror drift, downsouper import (strict and report mode), plus the audit-hardening class: boundary cases, error branches, exact-pinned cost values, mutant definitions, and seeded property tests (cursor roundtrip, keyset walks, windowing invariants, tag roundtrip). Runs on every commit and pre-merge.
1b. **Mutation gate (audit instrument):** `python3 soup_pp_spec.py --mutants` applies the 13 mutants of Appendix G to the source and requires each to make the suite fail; a kill only counts when the mutated module imports and the suite actually runs and fails. The gate must stay at 13/13; a surviving mutant means a new test is owed before merge.
2. **Integration (CI, minutes):** Django tests over views, privacy enforcement, moderation flows, API contract (the examples in section 8 double as fixtures), against real Postgres and MinIO in compose.
3. **End-to-end (nightly):** browser script walks a seeded soup: scroll 50 pages, repost, react, filter, export, import the export into a fresh instance, diff.
4. **Load (monthly, staging):** replay the 9.1 peak against the year-1 topology; gate: p95 under 300 ms with 5x headroom; export job at 20 GiB must complete and verify checksums.
5. **Restore drill (quarterly, published):** 10.3.

### 13.2 What the suite caught during drafting and audit (evidence the method works)

During drafting:
1. **Keyset off-by-one:** the first cursor implementation used the next page's first item as the cursor with a strict filter, silently dropping one post per page boundary, on every deep scroll. `test_full_walk_matches_sorted_snapshot` failed; the fix (cursor = last item of current page) is now invariant-tested.
2. **Tag-rule contradiction** in soup's own API documentation (7.4); resolved by decision, not by folklore.
3. **Backup overflow:** the cost model crashed at 250k users because no single Storage Box fits the media backup; the design now shards (10.1) and the test pins the behavior.

During the v1.0 audit (Appendix G):
4. **Importer contract violations:** `import_downsouper` emitted bodies that failed `validate_post` for link, video, and audio kinds (a `body` field that does not exist on those types, and a media URL set to a dict instead of the src string). Existing tests only exercised image/quote/regular, so the suite was green while the importer was wrong. Fixed with per-kind mapping; pinned by `test_all_kinds_satisfy_contracts`.
5. **DDL validator blind spot:** the validator only parsed constraint-style `FOREIGN KEY` clauses; all 15 column-level `REFERENCES` foreign keys in the canonical DDL were never checked, and a mutation retargeting one went undetected. Fixed; pinned by broken-DDL tests and mutation M13.
6. **Anonymous repost:** `can_repost` let an anonymous viewer repost an everyone post; reposting creates content and requires an account. The weak assertion that should have caught it (`assertFalse(x is False)`) asserted nothing and masked the hole; it failed only when the fix landed, proving its weakness. Fixed; pinned by `test_repost_only_everyone`.
7. **Three mutation survivors** (upload-limit boundary, required-index deletion, free-tier cost subtraction) each became a new pinned test: exact-10-MiB attachments are accepted, the nine load-bearing indexes are asserted by name, and the three scenario costs are pinned to the cent (re-pinned at v1.2 to 32.28 / 185.60 / 557.81 after the second-jurisdiction backup was priced, Appendix H).

### 13.3 Non-deterministic surfaces

Everything not in the spec suite is covered by integration tests with fixed seeds: feed ranking does not exist (recency only), recommendation does not exist, so the nondeterminism budget is tiny and lives in moderation heuristics only.

### 13.4 CI gates

Tests green (spec + integration), DDL validator green, mutation gate at 13/13 via `python3 soup_pp_spec.py --mutants`, coverage not below 96%, document audit script green, `--report` diff against committed model tables (any capacity/cost change must be a reviewed decision), lint + type-check (ruff, mypy), image build, cost alert check.

---

## 14. Migration plan

1. **Pre-launch:** publish the downsouper-format contract (the spec module's importer is the reference implementation) and validate it against real dumps from volunteers.
2. **Soft launch (invite-only):** seed invite codes through r/soup, Loforo, IRC/Discord; import early soups; run the community's own aesthetic against the four presets and adjust CSS defaults from their feedback.
3. **Import pipeline:** upload dump, background job maps posts (refusing unknown kinds), reconstructs attribution chains and reactions, fetches media from asset URLs where the original host still serves them, and produces an import report (counts by type, skipped items with reasons) that the user must acknowledge. The report mode is executable and tested (`import_downsouper_report`, verified: `test_import_report_mode`): refusals are recorded with reasons, never silent, and never abort the dump.
4. **Lost-content recovery (phase 3, optional, consent-based):** the ArchiveTeam "soup-io-grab" WARC set and Wayback captures can rehydrate public posts for users who want them; private soups are out of scope by design.
5. **Exit guarantee, day one:** the export endpoint ships in the MVP, and the association's statutes commit to 6 months notice + full export before any shutdown (10.5).

---

## 15. Governance, sustainability, legal

### 15.1 Structure

An association (Verein, fitting the Vienna/Metalab heritage) owns the domain, data, and infrastructure; membership open to any user with 30 days of account age; board elected annually; books public quarterly. No individual can unilaterally shut the service down (P5).

### 15.2 Funding

Donations + patron perks (badge, shorter import intervals, more soups, early features). Import intervals: free floor 60 minutes, patron floor 15 minutes; the schema pins the 15-minute floor and the free floor is app policy. Hard lines, constitutional: no ads in streams, no native ads, no reliability or export ever behind a paywall, no sale of user data. The cost model (11.2) is the fundraising pitch: running the community's home costs less per month than soup spent per day.

### 15.3 GDPR and content policy

EU hosting, data minimization (no tracking pixels, no third-party analytics, server logs 14 days), one-click export and erasure via API, DPO role inside the association, NSFW content allowed within a published policy decided with the community pre-launch; payment and hosting partners chosen for policy compatibility (risk R4).

---

## 16. Roadmap

| Phase | Duration | Exit criteria |
|---|---|---|
| 0: Foundation | 4 weeks | CI green, deploy pipeline, Postgres + backups + first restore drill done and published, auth, empty soup rendering in the black-pink skin |
| 1: MVP | 3-4 months | All F-IDs of section 4 with ACs met, spec suite green, 100 seeded exiles can import, scroll, repost, react, export |
| 2: Ecosystem | +3 months | reviews/events types, RSS import, API v1 public, moderation tooling complete, curated discovery, patron perks |
| 3: Reconnection | +3 months | ActivityPub: soups as actors, repost as Announce, reactions as replies; mobile posting app; archive rehydration pilot |

---

## 17. Risk register

| # | Risk | L | I | Response |
|---|---|---|---|---|
| R1 | Community does not come back | M | fatal | Validate before building: poll r/soup, Loforo, IRC; ship import + aesthetic fidelity first; invite-only launch creates scarcity, not growth pressure |
| R2 | Single maintainer burnout (the F2 pattern) | H | H | Association, runbooks, published drills forcing knowledge transfer, at least two people with production access (constitutional) |
| R3 | Media storage cost creep | M | M | Cost alert at 150% of model; a documented exit to Hetzner Object Storage as the EUR-priced alternative (R2 has no storage classes to downgrade into); the model shows the trigger points |
| R4 | Content policy vs host/payment processor | M | H | Decide policy with community pre-launch; choose hosts accordingly; document the escalation path |
| R5 | Federation scope creep | M | M | Timeboxed to "soups are followable actors"; anything beyond is a separate RFC |
| R6 | Name/legal conflict on "soup++" | L | L | Placeholder only; community names the association and domain |
| R7 | GDPR enforcement burden lands on volunteers | M | M | Tool-first compliance: export/erasure as tested API paths, minimal data, no analytics |

---

## 18. Appendices

### Appendix A: Computed model output (`--report`, verbatim)

<!-- soup-gen: appendix-a -->
```text
== soup++ computed model tables (deterministic, seed=42) ==

-- Traffic / capacity --
year-1 (10k users)           avg   0.69 rps, peak   6.94 rps, capacity  80.0 rps, headroom x11.52
soup-peak (70k active)       avg   5.79 rps, peak  57.87 rps, capacity 320.0 rps, headroom x5.53
10x soup-peak                avg  57.87 rps, peak  578.7 rps, capacity 320.0 rps, headroom x0.55

-- Storage (lognormal, median 80 posts, sigma 1.5, cap 50k) --
  10000 users:    2431137 posts, p99   2566, media     854.7 GiB, db     9.3 GiB
  70000 users:   17505666 posts, p99   2614, media    6154.3 GiB, db    66.8 GiB
 250000 users:   61645798 posts, p99   2603, media   21672.4 GiB, db   235.2 GiB

-- Monthly cost (EUR excl. VAT, Dec 2026 prices) --
year-1       total EUR   32.28 (app 8.99, db 0.0, backups 1.8, r2 14.09, box 3.2 [BX11/1TB] + 3.2 second-provider, domain 1.0, EUR/user 0.0032, 0.3% of soup 2020)
soup-peak    total EUR  185.60 (app 16.49, db 16.49, backups 6.6, r2 103.42, box 20.8 [BX31/10TB] + 20.8 second-provider, domain 1.0, EUR/user 0.0027, 1.9% of soup 2020)
stress 250k  total EUR  557.81 (app 16.49, db 16.49, backups 6.6, r2 354.83, box 81.2 [2x BX41/20TB] + 81.2 second-provider, domain 1.0, EUR/user 0.0022, 5.6% of soup 2020)

-- Export --
heavy user (21.5k)           7.60 GiB, 2.6 min at 50 MB/s
```
<!-- /soup-gen -->

### Appendix B: Benchmark output (`--bench`, reference run)

```text
-- deep pagination, page size 20, 200000 rows (SQLite stand-in) --
   depth  OFFSET ms  keyset ms
       0      0.005      0.006
    1000      0.369      0.006
    5000      2.025      0.006
    9900      4.034      0.006

-- endless-scroll DOM nodes (heavy user 21,501 posts, ~30 nodes/post) --
without windowing, full scroll: 645,030 DOM nodes
with keep_pages=3, page_size=20: 1,800 DOM nodes (0.28%)

-- repost-chain CTE, depth 20 --
chain walk: 0.016 ms, 21 posts traversed
```

Timings are machine-dependent (this is one reference run); the structural claims are not: the keyset column is constant across depths and runs, and the DOM window size is exact. The audit harness asserts both invariants on every run.

### Appendix C: Spec test inventory (97 tests, all green)

<!-- soup-gen: appendix-c-census -->
Post contracts (8), email classification (10), cursor codec (2), feed pagination (3), attribution (7), privacy (2), windowing (5), tag parsing (5), API examples (3), traffic (2), storage/cost (6), export (2), DDL (4), SQLite integration (3), downsouper import (7), audit hardening (23), report data (5).
<!-- /soup-gen --> The census is recomputed by the document audit script on every run and asserted against this list.

### Appendix D: Historical sources

See the research canvas "Soup.io (2007-2020): Feature Specification and Historical Research" for the full source table: official [API v1.1 docs](https://github.com/soup/clients/blob/master/v1.1/README.md), [FAQ](https://web.archive.org/web/20080921182854/http://faq.soup.io/) and [Kitchen](https://web.archive.org/web/20071018162726/http://kitchen.soup.io:80/) archives, [downsouper](https://github.com/ikari-pl/downsouper), [opensoup](https://github.com/soup/opensoup), [HN shutdown thread](https://news.ycombinator.com/item?id=23804496), [Trending Topics](https://www.trendingtopics.eu/soup-io-ein-kapitel-oesterreichischer-startup-geschichte-geht-zu-ende/), [rip.so](https://rip.so/soup-io.html), and pricing pages for [Hetzner](https://trackvps.com/hetzner-cloud-pricing), [Storage Box](https://www.hetzner.com/storage/storage-box/), and [Cloudflare R2](https://developers.cloudflare.com/r2/pricing/).

### Appendix E: Glossary

Soup (personal stream), repost (reblog with attribution), react (attached comment/like hybrid), origin (first post in a chain), direct source (the post you reposted), stealth (owner-only privacy), keyset cursor (opaque `(created_at, id)` pagination token), PITR (point-in-time recovery), drill (published restore rehearsal).

### Appendix F: Open questions for the community

1. Confirm the drop list (reviews/events deferred, firehose killed) with r/soup, Loforo, and the Polish/German exile spaces before phase 1.
2. Name and legal home: association name, domain, statutes.
3. Content policy text for NSFW: to be drafted with the community pre-launch (R4).
4. Whether the ActivityPub bridge should also accept inbound follows-only accounts (phase 3 scope guard).

### Appendix G: Audit report (v1.0 -> v1.1)

Method: reproducibility re-run from the published artifacts, static analysis (AST, unused imports), per-class test census, coverage measurement (stdlib `trace`, AST-executable-line denominator, import traced), 13-mutant mutation testing of the suite, and a document audit script checking frontmatter, verbatim appendix equality against live `--report`/`--bench` output, em-dash absence, Mermaid lint, section cross-references, and every headline figure against the computed model.

Findings and resolutions:

| # | Severity | Finding | Resolution |
|---|---|---|---|
| S1 | critical | downsouper importer emitted contract-violating bodies for link/video/audio (`body` field not on those types; media URL set to a dict) | per-kind mapping (`_downsouper_body`); pinned by `test_all_kinds_satisfy_contracts` and a string-list variant test |
| S2 | minor | unused `json` import | removed |
| S3 | minor | email classifier appended empty strings to notes for non-mp3 audio | note only appended for mp3 |
| S4 | minor | `can_repost` allowed anonymous viewers to repost | login required; old weak assertion (`assertFalse(x is False)`) replaced with explicit cases |
| S5 | minor | `dom_window` accepted negative page indices | guard + test |
| S6 | minor | uncovered error branches: unknown post type, mixed attachments, multi-link emails, unknown privacy, DDL validator error paths, report/bench modes | all covered by `AuditHardeningTests`; suite coverage 65.1% -> 98.3% (AST denominator) |
| S7 | minor | bench claimed in doc 7.2 (chain CTE) was not produced by the shipped `--bench` | chain benchmark restored to `--bench`; doc cites the reference run |
| S8 | high | DDL validator ignored all 15 column-level `REFERENCES` foreign keys; mutation retargeting one survived | validator extended (constraint-style + column-level); pinned by broken-DDL tests and mutation M13 |
| D1 | minor | Appendix C inventory summed to 65 against 64 actual tests (email class miscounted) | recomputed programmatically; now 83 with per-class census |
| D2 | note | bench timings vary run to run (doc pinned one run as "verbatim") | appendix relabeled "reference run"; audit script asserts the invariant columns instead |
| D3 | note | cost tests were threshold-only; free-tier mutation survived | costs pinned to the cent (29.08 / 164.80 / 476.61); required indexes pinned by name; upload boundary pinned |

Mutation results: 12/12 killed at v1.0 audit start for the original mutant set (3 survivors became tests), 13/13 after adding M13 (column-level FK) and the fixes. Coverage: 98.3% of 819 AST-executable lines; the remainder is CLI dispatch and two validator branches, both exercised by the audit harness via subprocess. Document audit: all checks green after fixes, including verbatim equality of Appendix A with live `--report` output and exact equality of the DOM/depth structure of Appendix B.

**The mutation set (M1-M13).** The gate is executable (`python3 soup_pp_spec.py --mutants`); each mutant is a single uniquely-anchored source change (anchors pinned by `test_mutant_definitions`), and a kill only counts when the mutated module imports and the suite runs and fails. The set is the normative one referenced by 13.1 and 13.4.

<!-- soup-gen: mutant-table -->
| Mutant | Name | Simulated regression |
|---|---|---|
| M1 | keyset-cursor-inclusive | cursor filter < becomes <= (duplicate at every page boundary) |
| M2 | upload-limit-off-by-one | exact-10-MiB attachments rejected (> becomes >=) |
| M3 | broken-chain-check-removed | broken repost links raise KeyError instead of ValueError |
| M4 | attribution-format-swapped | two-hop attribution line renders fields in wrong order |
| M5 | friends-privacy-inverted | friends visibility check inverted |
| M6 | anonymous-repost-allowed | login requirement removed from can_repost |
| M7 | window-eviction-off-by-one | DOM window keeps one page too many (eviction broken) |
| M8 | tag-comma-precedence-removed | tags always whitespace-split (soup doc contradiction resurfaces) |
| M9 | required-index-deleted | posts_origin index dropped from the canonical DDL |
| M10 | r2-free-tier-unsubtracted | R2 free 10 GB no longer subtracted from the bill |
| M11 | video-host-check-removed | video-site detection removed (YouTube links become link posts) |
| M12 | quote-source-dropped | importer drops the quote citation |
| M13 | column-level-fk-unvalidated | DDL validator stops checking column-level REFERENCES foreign keys |
<!-- /soup-gen -->

### Appendix H: Audit report (v1.1 -> v1.2)

Method: full re-verification of both artifacts with a mechanical document audit harness (`audit_doc.py`, delivered alongside the spec): verbatim equality of Appendix A against live `--report` output; structural equality of the 7.1 benchmark table with the Appendix B reference run; live census against every test-count claim; per-class census against Appendix C; cross-reference resolution; em-dash absence; every headline figure recomputed from the model; cost-breakdown summation to the cent; live mutation gate; coverage measurement (sys.settrace line tracer, AST-executable-line denominator, docstrings excluded); and CLI dispatch exercised via subprocess (`--report`, `--bench`, `--mutants`).

Findings and resolutions:

| # | Severity | Finding | Resolution |
|---|---|---|---|
| H1 | high | 9.5 described two VMs at year-1 and three at soup peak, but the pinned cost model pays for one VM at year-1 and two at peak; no worker VM is priced anywhere | topology text and diagram aligned to the model: one CX33 at year-1 (app, worker, database co-located), two CX43 at peak (app+worker, database); a dedicated worker VM is now a documented scale-out option that requires re-pinning the cost table, not a silent change |
| H2 | high | 10.1's second-jurisdiction backup was mandated as non-negotiable but never priced, while 11.2 claimed a complete computed cost ceiling | priced as a second Storage Box of the same tier; totals re-pinned (32.28 / 185.60 / 557.81); F3, 11.2, 13.2 updated; pinned by `test_costs_pinned_exact` and `test_second_backup_priced` |
| H3 | high | 13.1/13.4 mandated a 13-mutant CI gate attributed to Appendix G, but no artifact enumerated or implemented the mutants | `MUTANTS` list and `--mutants` mode added to the spec; M1-M13 enumerated in Appendix G; anchors pinned by `test_mutant_definitions`; gate re-verified 13/13 with every kill attributed to a domain test |
| H4 | minor | the importer emitted contract-invalid bodies for media kinds with a missing source (image/video/audio/file with no src); `test_all_kinds_satisfy_contracts` covered only 6 of 9 kinds while 4.11 claimed every mapped kind | missing media is now refused (strict mode) or skipped with a reason (report mode); the contract test covers all nine kinds; pinned by `test_missing_media_refused` |
| H5 | minor | 14.3 required an import report (counts by type, skipped items with reasons) but the importer could only abort the whole dump | `import_downsouper_report` added: never aborts, records every refusal with a reason, counts by type; pinned by `test_import_report_mode` |
| H6 | minor | the importer dropped the reaction target although 14.3 promises reaction reconstruction | `reacts_to_permalink` preserved from downsouper's `original_post`; pinned by `test_reaction_target_preserved` on the real fixture |
| H7 | minor | the SQLite mirror covered 6 of 10 tables while 6.2 claimed the mirror cannot drift | mirror extended to all ten tables and 7 of 9 indexes; the drift test now requires full table parity and index parity (only the two GIN indexes are PostgreSQL-only) |
| H8 | minor | cross-reference and figure errors: the backup design is 10.1, not 10.2 (1.2, 9.4); the chain CTE cost was quoted as 0.017 ms in 9.4 against 0.016 ms in 7.2 and Appendix B; the email classifier was credited with 11 cases against 10 real ones (7.3); the heavy-user stream is 1,076 pages at page size 20, not 2,151 (7.1); the 7.1 benchmark table was a second, divergent timing run | all fixed; 7.1 now cites the same reference run as Appendix B, and the audit harness asserts the two tables are structurally equal |
| H9 | minor | cost breakdowns in 11.2 and the `--report` lines omitted backups, domain, and the second box, so displayed components did not sum to the totals | every component is displayed; the audit harness asserts each breakdown sums exactly to its total |
| H10 | minor | 4.1 stated a 1-35 character slug limit with no schema constraint; 15.2 promised shorter patron import intervals while the DDL floored all imports at 60 minutes, making the perk impossible | slug CHECK added to DDL and mirror; interval floor lowered to 15 minutes (free tier stays 60 by policy); pinned by `test_slug_and_interval_constraints_pinned` |
| H11 | note | the spec's `validate_ddl` docstring said 9 unchecked column-level foreign keys; the correct count is 15 | fixed |
| H12 | note | section 3 claimed a four-figure annual budget; the model computes EUR 387/year at year-1 scale | reworded to match the model |
| H13 | note | R3 cited an R2 storage class, which R2 does not offer | reworded to a documented exit to Hetzner Object Storage |
| H14 | note | the first v1.2 implementation of the mutation gate counted crashes as kills (a harness SyntaxError vacuously killed all 13 mutants in under a second), and the gate's own anchor self-check killed every mutant self-referentially, masking weak domain coverage | the gate only counts a kill when the mutated module imports and the suite runs and fails; the anchor self-check skips itself inside gate runs; every kill is now attributed to a named domain test and re-verified |

Mutation gate: 13/13 killed, every kill attributed to a domain test. Coverage: 96.2% of 1074 AST-executable lines; the remainder is CLI dispatch (the `--report`/`--json`/`--bench`/`--mutants` entry points) and the gate-only skip branch, exercised via subprocess by the audit harness. Tests: 97, about 1 second. Document audit: all checks green, including verbatim Appendix A equality, exact breakdown sums, and census equality with Appendix C.