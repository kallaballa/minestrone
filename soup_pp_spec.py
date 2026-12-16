"""
soup++ executable specification (single file, stdlib only).

Every deterministic core of the soup++ design is implemented here and verified
by the unittest suite at the bottom. Run:

    python3 soup_pp_spec.py            # run all spec tests
    python3 soup_pp_spec.py --report   # print computed model tables (doc appendix)
    python3 soup_pp_spec.py --json     # emit the computed model tables as JSON
    python3 soup_pp_spec.py --bench    # run design-decision benchmarks (doc appendix)
    python3 soup_pp_spec.py --mutants  # mutation gate: 13 mutants, all must be killed

Sections
  1.  Post type contracts (from the official soup.io API v1.1 documentation)
  2.  Post-by-email classification (from the official soup.io FAQ, 2008)
  3.  Keyset cursor codec and feed pagination (the /since/ model)
  4.  Attribution chains ("reposted from X via Y")
  5.  Privacy visibility matrix (everyone / friends / stealth)
  6.  Endless-scroll DOM windowing (the 1 GB Firefox fix)
  7.  Traffic / capacity model
  8.  Storage and monthly cost model (prices pinned Dec 2026, see PRICES)
  9.  Export sizing / throughput estimator
  10. Canonical PostgreSQL DDL + consistency validator + SQLite mirror
  11. downsouper JSON import (community migration format)
  12. Mutation gate (13 targeted mutants; the suite must kill every one)

Historical anchors used by the models (sources in the design document):
  - heavy user: 21,501 posts / 11 years, 19 GiB media, 48 MiB JSON export
  - soup peak: ~70k active users, ~1M visits/month
  - soup 2020: ~6M registered accounts, EUR 10k/month costs vs EUR 1.5k revenue
  - 2017 data loss: restored from a 2015 backup (durability is spec item #1)
"""

from __future__ import annotations

import base64
import json
import math
import os
import random
import re
import sqlite3
import sys
import time
import unittest
from dataclasses import dataclass, field
from datetime import datetime, timezone

# ---------------------------------------------------------------------------
# 1. Post type contracts (official soup API v1.1 field spec)
# ---------------------------------------------------------------------------

POST_TYPES: dict[str, dict] = {
    # type: {"fields": allowed body fields, "requires_one_of": mandatory groups}
    "regular": {"fields": {"title", "body", "source"}, "requires_one_of": []},
    "link":    {"fields": {"url", "caption", "description"}, "requires_one_of": []},
    "quote":   {"fields": {"quote", "source"}, "requires_one_of": []},
    "image":   {"fields": {"url", "file", "description", "source"}, "requires_one_of": [["url", "file"]]},
    "video":   {"fields": {"url", "embed_code", "file", "description"}, "requires_one_of": [["url", "embed_code", "file"]]},
    "file":    {"fields": {"url", "file", "description"}, "requires_one_of": [["url", "file"]]},
    "audio":   {"fields": {"file", "description", "source"}, "requires_one_of": [["file"]]},
    "review":  {"fields": {"title", "review", "rating", "url", "file"}, "requires_one_of": []},
    "event":   {"fields": {"title", "location", "description", "start_date", "end_date", "url", "file"}, "requires_one_of": []},
}

# Post types shipped at MVP launch (reviews/events deferred to phase 2,
# per the drop list; schema slots kept).
MVP_POST_TYPES = {"regular", "link", "quote", "image", "video", "file", "audio"}

UPLOAD_LIMIT_BYTES = 10 * 1024 * 1024  # 10 MiB, soup parity (API feature flag 10485760)

PRIVACY_LEVELS = ("everyone", "friends", "stealth")
GROUP_PRIVACY_LEVELS = ("open", "approval", "invite")
GROUP_ROLES = ("owner", "admin", "approved")


def validate_post(post_type: str, body: dict) -> list[str]:
    """Return a list of contract violations (empty list = valid)."""
    errors: list[str] = []
    if post_type not in POST_TYPES:
        return [f"unknown post type {post_type!r}"]
    contract = POST_TYPES[post_type]
    for k in body:
        if k not in contract["fields"]:
            errors.append(f"field {k!r} not allowed on {post_type!r}")
    for group in contract["requires_one_of"]:
        if not any(g in body and body[g] not in (None, "") for g in group):
            errors.append(f"{post_type!r} requires one of {group}")
    if post_type == "review":
        r = body.get("rating")
        if r is not None and (not isinstance(r, int) or isinstance(r, bool) or not 0 <= r <= 5):
            errors.append("review.rating must be an integer 0..5")
    if post_type == "event":
        for k in ("start_date", "end_date"):
            v = body.get(k)
            if v is not None and not _looks_like_rfc2822(v):
                errors.append(f"event.{k} must be RFC 2822, got {v!r}")
    return errors


def _looks_like_rfc2822(value: str) -> bool:
    try:
        datetime.strptime(value, "%a, %d %b %Y %H:%M:%S %z")
        return True
    except (ValueError, TypeError):
        return False


# ---------------------------------------------------------------------------
# 2. Post-by-email classification (official soup.io FAQ rules, Aug 2008)
# ---------------------------------------------------------------------------

IMAGE_MIMES = {"image/jpeg", "image/png", "image/gif", "image/webp"}
AUDIO_MIMES = {"audio/mpeg", "audio/mp3", "audio/ogg", "audio/flac", "audio/mp4"}
VIDEO_URL_HOSTS = {
    "youtube.com", "www.youtube.com", "youtu.be", "m.youtube.com",
    "vimeo.com", "www.vimeo.com", "dailymotion.com", "video.google.com",
}
_BARE_URL_RE = re.compile(r"^https?://\S+$")


@dataclass
class Attachment:
    filename: str
    mime: str
    size: int


@dataclass
class InboundEmail:
    subject: str
    body: str
    attachments: list[Attachment] = field(default_factory=list)


@dataclass
class PostDecision:
    """One inbound email -> zero or more posts (one per media attachment)."""
    posts: list[dict] = field(default_factory=list)
    error: str | None = None
    notes: list[str] = field(default_factory=list)


def _bare_urls(lines: list[str]) -> list[str]:
    return [ln.strip() for ln in lines if _BARE_URL_RE.match(ln.strip())]


def _host_of(url: str) -> str:
    m = re.match(r"https?://([^/]+)", url)
    return m.group(1).lower() if m else ""


def classify_email(mail: InboundEmail) -> PostDecision:
    """Deterministic soup FAQ-2008 classification.

    Precedence (fixed, test-enforced):
      1. image attachments      -> one image post per image (subject = body)
      2. other attachments      -> one audio post per audio file, else one file
                                   post per file (mp3 gets the player widget)
      3. subject "quote from X" -> quote post (attribution = X, quote = body)
      4. video-site bare link   -> video post (subject = description)
      5. any other bare link    -> link post (subject = caption, rest = body)
      6. anything else          -> text post (subject = title)
    Oversize attachments (> 10 MiB) are rejected with an error.
    """
    decision = PostDecision()

    images = [a for a in mail.attachments if a.mime in IMAGE_MIMES]
    others = [a for a in mail.attachments if a.mime not in IMAGE_MIMES]

    for a in mail.attachments:
        if a.size > UPLOAD_LIMIT_BYTES:
            decision.error = f"attachment {a.filename!r} exceeds {UPLOAD_LIMIT_BYTES} bytes"
            return decision

    if images:
        for a in images:
            decision.posts.append({
                "type": "image",
                "body": {"file": a.filename, "description": mail.subject},
            })
        if others:
            decision.notes.append("mixed attachments: images posted, non-images also handled")
        if not others:
            return decision

    for a in others:
        if a.mime in AUDIO_MIMES:
            decision.posts.append({
                "type": "audio",
                "body": {"file": a.filename, "description": mail.subject},
            })
            if a.mime == "audio/mpeg":
                decision.notes.append(f"{a.filename}: mp3 player widget")
        else:
            decision.posts.append({"type": "file", "body": {"file": a.filename, "description": mail.subject}})
    if mail.attachments:
        return decision

    lines = [ln for ln in mail.body.splitlines()]
    urls = _bare_urls(lines)
    subject = mail.subject.strip()

    if subject.lower().startswith("quote from"):
        attribution = subject[len("quote from"):].strip() or "unknown"
        decision.posts.append({"type": "quote", "body": {"quote": mail.body, "source": attribution}})
        return decision

    video_urls = [u for u in urls if _host_of(u) in VIDEO_URL_HOSTS]
    if video_urls:
        decision.posts.append({"type": "video", "body": {"url": video_urls[0], "description": subject}})
        return decision

    if urls:
        rest = "\n".join(ln for ln in lines if ln.strip() not in urls).strip()
        decision.posts.append({
            "type": "link",
            "body": {"url": urls[0], "caption": subject, "description": rest},
        })
        if len(urls) > 1:
            decision.notes.append(f"{len(urls) - 1} further bare link(s) appended to description")
            decision.posts[-1]["body"]["description"] = (rest + "\n" + "\n".join(urls[1:])).strip()
        return decision

    decision.posts.append({"type": "regular", "body": {"title": subject or None, "body": mail.body}})
    return decision


# ---------------------------------------------------------------------------
# 3. Keyset cursor codec and feed pagination (the /since/ model)
# ---------------------------------------------------------------------------

def encode_cursor(created_us: int, post_id: int) -> str:
    """Opaque, tamper-evident-enough cursor: base64url(us ':' id)."""
    raw = f"{int(created_us)}:{int(post_id)}".encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[int, int]:
    pad = "=" * (-len(cursor) % 4)
    try:
        us, pid = base64.urlsafe_b64decode(cursor + pad).decode().split(":")
        return int(us), int(pid)
    except Exception as exc:  # noqa: BLE001 - any malformed cursor is a 400
        raise ValueError(f"malformed cursor {cursor!r}") from exc


def keyset_page(items: list[tuple], cursor: tuple[int, int] | None, limit: int) -> tuple[list, tuple | None]:
    """items: list of (created_us, id, payload) in arbitrary order.

    Returns (page, next_cursor). Ordering key is (created_us, id) DESC.
    Guarantee: stable under inserts newer than the cursor (no dups, no gaps).
    """
    ordered = sorted(items, key=lambda t: (t[0], t[1]), reverse=True)
    if cursor is None:
        window = ordered
    else:
        window = [t for t in ordered if (t[0], t[1]) < cursor]
    page = window[:limit]
    has_more = len(window) > limit
    # Cursor = key of the LAST item on this page; the strict `<` filter on the
    # next call excludes exactly this page (all its keys are >= the cursor).
    next_cursor = (page[-1][0], page[-1][1]) if (has_more and page) else None
    return page, next_cursor


# ---------------------------------------------------------------------------
# 3b. Tag parsing (official soup API v1.1: "Tags are either separated by
#     white-space or comma. A mixture of both is not supported.")
# ---------------------------------------------------------------------------

def parse_tags(raw: str) -> list[str]:
    """Deterministic tag parsing.

    The official soup API v1.1 doc says "separated by white-space or comma,
    a mixture of both is not supported" - but its own link-post example uses
    `"first tag, second tag"`, i.e. multi-word comma-separated tags. The spec
    executable surfaced this contradiction; soup++ resolves it with COMMA
    PRECEDENCE: if the string contains a comma, commas separate tags and tags
    may contain spaces; otherwise whitespace separates single-word tags.
    """
    if not raw or not raw.strip():
        return []
    if "," in raw:
        return [t.strip() for t in raw.split(",") if t.strip()]
    return raw.split()


# ---------------------------------------------------------------------------
# 3c. API request examples (validated against the post contract by tests)
# ---------------------------------------------------------------------------

API_EXAMPLES = {
    "create_regular": {
        "type": "regular",
        "body": {"title": "Great content", "body": "lorem ipsulum"},
        "tags": "old",
    },
    "create_link": {
        "type": "link",
        "body": {"url": "https://soup.example", "caption": "Your own space in the net",
                 "description": "Soup is an awesome place where you can do much..."},
        "tags": "first tag, second tag",
    },
    "create_quote": {
        "type": "quote",
        "body": {"quote": "lorem ipsulum", "source": "awesome book"},
        "tags": "books",
    },
    "create_image": {
        "type": "image",
        "body": {"url": "http://imgs.xkcd.com/comics/coupon_code.png",
                 "description": "Another XKCD comic", "source": "http://xkcd.com"},
        "tags": "xkcd comic",
    },
    "create_video": {
        "type": "video",
        "body": {"url": "http://www.youtube.com/watch?v=uq83lU6nuS8",
                 "description": "A direct video link"},
        "tags": "youtube, video, example",
    },
    "create_file": {
        "type": "file",
        "body": {"url": "http://www.cs.uiuc.edu/homes/snir/PPP/models/gotoharmful.pdf",
                 "description": "A must read why goto is considered harmful"},
        "tags": "compsci",
    },
    "create_audio": {
        "type": "audio",
        "body": {"file": "bootleg.mp3", "description": "live at the arena"},
        "tags": "music",
    },
    "create_event": {
        "type": "event",
        "body": {"title": "soup++ meetup", "location": "Vienna",
                 "description": "Come by and get red",
                 "start_date": "Tue, 01 Apr 2025 22:00:42 +0200",
                 "end_date": "Tue, 01 Apr 2025 22:42:00 +0200"},
        "tags": "attend",
    },
}


# ---------------------------------------------------------------------------
# 4. Attribution chains


# ---------------------------------------------------------------------------

def attribution_chain(post_id: int, posts: dict[int, dict]) -> list[int]:
    """Walk reposted_via from a post back to its origin.

    posts: {id: {"reposted_via": id|None, "soup": str}}
    Returns [origin_id, ..., direct_source_id] (excludes the post itself).
    Raises ValueError on cycles or broken links (integrity is a hard invariant).
    """
    chain: list[int] = []
    seen: set[int] = set()
    cur = posts[post_id].get("reposted_via")
    while cur is not None:
        if cur in seen:
            raise ValueError(f"repost cycle detected at post {cur}")
        if cur not in posts:
            raise ValueError(f"broken repost chain: post {cur} missing")
        seen.add(cur)
        chain.append(cur)
        cur = posts[cur].get("reposted_via")
    chain.reverse()  # origin ... direct source
    return chain


def render_attribution(chain: list[int], posts: dict[int, dict]) -> str | None:
    """Render the soup-style attribution line.

    chain: [origin_id, ..., direct_source_id] as returned by attribution_chain.
      len 0 -> original post (None)
      len 1 -> "reposted from {direct}"
      len 2 -> "reposted from {direct} via {origin}"   (soup kitchen format)
      len>2 -> "reposted from {direct} via {origin} (+n hops)"  full chain in API
    """
    if not chain:
        return None
    direct = posts[chain[-1]]["soup"]
    if len(chain) == 1:
        return f"reposted from {direct}"
    origin = posts[chain[0]]["soup"]
    if len(chain) == 2:
        return f"reposted from {direct} via {origin}"
    return f"reposted from {direct} via {origin} (+{len(chain) - 2} hops)"


# ---------------------------------------------------------------------------
# 5. Privacy visibility matrix
# ---------------------------------------------------------------------------

@dataclass
class Viewer:
    user_id: int | None  # None = anonymous


def can_view_post(post_privacy: str, soup_privacy: str, author_id: int,
                  viewer: Viewer, author_follows_viewer: bool) -> bool:
    """soup semantics: 'friends' = the people the AUTHOR follows.

    soup-level privacy gates everything; post-level privacy then applies.
    """
    if soup_privacy == "stealth":
        return viewer.user_id is not None and viewer.user_id == author_id
    if post_privacy == "everyone":
        return True
    if viewer.user_id is None:
        return False
    if viewer.user_id == author_id:
        return True
    if post_privacy == "friends":
        return author_follows_viewer
    if post_privacy == "stealth":
        return False
    raise ValueError(f"unknown privacy {post_privacy!r}")


def can_repost(post_privacy: str, soup_privacy: str, author_id: int,
               viewer: Viewer, author_follows_viewer: bool) -> bool:
    """Reposting requires login, view rights, and 'everyone' posts (soup parity).

    Audit fix: the original spec let an anonymous viewer 'repost' an everyone
    post; reposting creates content and therefore requires an account.
    """
    if viewer.user_id is None:
        return False
    return post_privacy == "everyone" and can_view_post(
        post_privacy, soup_privacy, author_id, viewer, author_follows_viewer)


# ---------------------------------------------------------------------------
# 6. Endless-scroll DOM windowing
# ---------------------------------------------------------------------------

def dom_window(page_index: int, page_size: int, keep_pages: int, total_posts: int) -> list[int]:
    """Indices of posts kept in the DOM while viewing page `page_index`.

    Invariant: |window| <= keep_pages * page_size, window always contains the
    current page, and scrolling forward evicts exactly page_size old indices.
    """
    if page_size <= 0 or keep_pages <= 0:
        raise ValueError("page_size and keep_pages must be positive")
    if page_index < 0:
        raise ValueError("page_index must be >= 0")
    first = max(0, page_index - keep_pages + 1) * page_size
    last = min(total_posts, (page_index + 1) * page_size)
    return list(range(first, last))


# ---------------------------------------------------------------------------
# 7. Traffic / capacity model
# ---------------------------------------------------------------------------

SECONDS_PER_MONTH = 30 * 24 * 3600


def traffic_model(visits_per_month: int, pv_per_visit: float, peak_factor: float,
                  workers: int, render_seconds: float) -> dict:
    avg_rps = visits_per_month * pv_per_visit / SECONDS_PER_MONTH
    peak_rps = avg_rps * peak_factor
    capacity_rps = workers / render_seconds
    return {
        "avg_rps": round(avg_rps, 2),
        "peak_rps": round(peak_rps, 2),
        "capacity_rps": round(capacity_rps, 1),
        "headroom": round(capacity_rps / peak_rps, 2) if peak_rps else float("inf"),
    }


# ---------------------------------------------------------------------------
# 8. Storage and monthly cost model (prices pinned Dec 2026)
# ---------------------------------------------------------------------------

PRICES_EUR = {
    # Hetzner Cloud, DE/FI, since 15 Jun 2026, excl. VAT, incl. mandatory IPv4
    "hetzner_CX23": 5.99,   # 2 vCPU / 4 GB  (5.49 + 0.50 IPv4)
    "hetzner_CX33": 8.99,   # 4 vCPU / 8 GB
    "hetzner_CX43": 16.49,  # 8 vCPU / 16 GB
    "hetzner_backup_addon_pct": 0.20,  # +20% of server price, 7 daily slots
    # Hetzner Storage Box, excl. VAT
    "storagebox_BX11_1TB": 3.20,
    "storagebox_BX21_5TB": 10.90,
    "storagebox_BX31_10TB": 20.80,
    "storagebox_BX41_20TB": 40.60,
    # Cloudflare R2, USD (egress free; 10 GB free tier)
    "r2_storage_usd_per_gb_month": 0.015,
    "r2_class_a_usd_per_million": 4.50,
    "r2_class_b_usd_per_million": 0.36,
    "r2_free_gb": 10.0,
    # Assumption: 1 USD = 0.92 EUR (update when budgeting for real)
    "usd_to_eur": 0.92,
    "domain_per_year": 12.0,
    # Historical comparator: soup.io 2020
    "soup_2020_monthly_cost_eur": 10000.0,
    "soup_2020_revenue_eur": 1500.0,
    "soup_peak_active_users": 70000,
}


def storage_model(n_users: int, median_posts: int = 80, sigma: float = 1.5,
                  cap: int = 50000, media_fraction: float = 0.4,
                  mb_per_media_post: float = 0.9, kb_per_post_row: float = 4.0,
                  seed: int = 42, per_user: list[int] | None = None) -> dict:
    """Seeded lognormal posts-per-user simulation -> storage totals.

    Anchors: heavy user 21.5k posts / 19 GiB media (~0.9 MB per media post);
    48 MiB JSON for 21.5k posts (~2.2 KB/post). Pass `per_user` to use exact
    counts instead of the simulation (used by the anchor test).
    """
    if per_user is not None:
        assert len(per_user) == n_users
        per_user_counts = per_user
    else:
        rng = random.Random(seed)
        mu = math.log(median_posts)
        per_user_counts = [min(cap, max(0, round(math.exp(rng.gauss(mu, sigma))))) for _ in range(n_users)]
    total_posts = sum(per_user_counts)
    media_gb = total_posts * media_fraction * mb_per_media_post / 1024
    db_gb = total_posts * kb_per_post_row / 1024 / 1024
    return {
        "users": n_users,
        "total_posts": total_posts,
        "p99_posts": sorted(per_user_counts)[max(0, int(n_users * 0.99) - 1)] if n_users else 0,
        "media_gb": round(media_gb, 1),
        "db_gb": round(db_gb, 1),
    }


def _storagebox_for(media_gb: float) -> tuple[str, float]:
    """Cheapest Storage Box fit for the backup (media + db + churn headroom).

    Beyond 20 TB the backup shards across multiple BX41 units (restic
    repositories shard naturally); the design doc flags this as the point
    where the second-provider backup needs re-architecting.
    """
    need_gb = media_gb + 50  # headroom for db dumps + churn
    tiers = [
        (PRICES_EUR["storagebox_BX11_1TB"], 1000, "BX11/1TB"),
        (PRICES_EUR["storagebox_BX21_5TB"], 5000, "BX21/5TB"),
        (PRICES_EUR["storagebox_BX31_10TB"], 10000, "BX31/10TB"),
        (PRICES_EUR["storagebox_BX41_20TB"], 20000, "BX41/20TB"),
    ]
    for price, cap_gb, name in tiers:
        if need_gb <= cap_gb:
            return name, price
    units = math.ceil(need_gb / 20000)
    return f"{units}x BX41/20TB", round(units * PRICES_EUR["storagebox_BX41_20TB"], 2)


def monthly_cost(n_users: int, visits_per_month: int, pv_per_visit: float,
                 split_app_db: bool, media_gb: float | None = None,
                 db_gb: float | None = None) -> dict:
    """Monthly infrastructure cost in EUR (excl. VAT). Deterministic.

    Topology: app VM (+ db VM when split), Hetzner backups addon (+20%),
    R2 for media serving (zero egress), Storage Box for the backup copy,
    a second Storage Box of the same tier for the second-jurisdiction copy
    (doc 10.1: quarterly full restic snapshot to a second provider; a
    member-hosted NAS is the free fallback, the model prices the paid case),
    domain amortised.
    """
    if media_gb is None or db_gb is None:
        sm = storage_model(n_users)
        media_gb, db_gb = sm["media_gb"], sm["db_gb"]

    app_vm = PRICES_EUR["hetzner_CX43"] if split_app_db else PRICES_EUR["hetzner_CX33"]
    db_vm = PRICES_EUR["hetzner_CX43"] if split_app_db else 0.0
    backups = (app_vm + db_vm) * PRICES_EUR["hetzner_backup_addon_pct"]

    billable_gb = max(0.0, media_gb - PRICES_EUR["r2_free_gb"])
    r2_storage = billable_gb * PRICES_EUR["r2_storage_usd_per_gb_month"] * PRICES_EUR["usd_to_eur"]
    reads_per_month = visits_per_month * pv_per_visit * 2  # ~2 media GETs per page
    r2_reads = reads_per_month / 1e6 * PRICES_EUR["r2_class_b_usd_per_million"] * PRICES_EUR["usd_to_eur"]
    r2_writes = (n_users * 30) / 1e6 * PRICES_EUR["r2_class_a_usd_per_million"] * PRICES_EUR["usd_to_eur"]

    box_name, box_price = _storagebox_for(media_gb)
    second_box_price = box_price  # second-jurisdiction copy: same tier, second provider
    domain = PRICES_EUR["domain_per_year"] / 12

    total = (app_vm + db_vm + backups + r2_storage + r2_reads + r2_writes
             + box_price + second_box_price + domain)
    return {
        "users": n_users,
        "app_vm_eur": round(app_vm, 2),
        "db_vm_eur": round(db_vm, 2),
        "hetzner_backups_eur": round(backups, 2),
        "r2_storage_eur": round(r2_storage, 2),
        "r2_reads_eur": round(r2_reads, 2),
        "r2_writes_eur": round(r2_writes, 2),
        "storage_box_eur": round(box_price, 2),
        "storage_box_tier": box_name,
        "second_provider_box_eur": round(second_box_price, 2),
        "domain_eur": round(domain, 2),
        "total_eur": round(total, 2),
        "eur_per_user_month": round(total / n_users, 4) if n_users else 0.0,
        "vs_soup_2020_pct": round(100 * total / PRICES_EUR["soup_2020_monthly_cost_eur"], 1),
    }


# ---------------------------------------------------------------------------
# 9. Export sizing / throughput estimator
# ---------------------------------------------------------------------------

def export_estimate(total_posts: int, kb_per_post_json: float = 2.2,
                    mb_per_post_media_avg: float = 0.36,
                    throughput_mb_per_s: float = 50.0) -> dict:
    json_gb = total_posts * kb_per_post_json / 1024 / 1024
    media_gb = total_posts * mb_per_post_media_avg / 1024
    total_gb = json_gb + media_gb
    seconds = total_gb * 1024 / throughput_mb_per_s
    return {
        "total_posts": total_posts,
        "json_gb": round(json_gb, 2),
        "media_gb": round(media_gb, 2),
        "total_gb": round(total_gb, 2),
        "minutes_at_throughput": round(seconds / 60, 1),
    }


# ---------------------------------------------------------------------------
# 10. Canonical PostgreSQL DDL + validator + SQLite mirror
# ---------------------------------------------------------------------------

POSTGRES_DDL = r"""
-- soup++ canonical schema, PostgreSQL 16. Every object the app touches.
CREATE TABLE users (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    email         TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    language      TEXT NOT NULL DEFAULT 'en' CHECK (language IN ('en','de')),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    invited_by    BIGINT,
    CONSTRAINT users_email_unique UNIQUE (lower(email)),
    CONSTRAINT users_invited_by_fk FOREIGN KEY (invited_by) REFERENCES users (id)
);

CREATE TABLE soups (
    id               BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    owner_user_id    BIGINT NOT NULL REFERENCES users (id),
    slug             TEXT NOT NULL,
    title            TEXT NOT NULL DEFAULT '',
    description_html TEXT NOT NULL DEFAULT '',
    avatar_key       TEXT,
    skin_preset      TEXT NOT NULL DEFAULT 'black-pink',
    custom_css       TEXT,
    privacy          TEXT NOT NULL DEFAULT 'everyone' CHECK (privacy IN ('everyone','friends','stealth')),
    is_group         BOOLEAN NOT NULL DEFAULT FALSE,
    group_privacy    TEXT CHECK (group_privacy IN ('open','approval','invite')),
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT soups_slug_unique UNIQUE (slug),
    CONSTRAINT soups_slug_length CHECK (char_length(slug) BETWEEN 1 AND 35),
    CONSTRAINT soups_group_privacy_required CHECK (NOT is_group OR group_privacy IS NOT NULL)
);

CREATE TABLE memberships (
    soup_id  BIGINT NOT NULL REFERENCES soups (id),
    user_id  BIGINT NOT NULL REFERENCES users (id),
    role     TEXT NOT NULL CHECK (role IN ('owner','admin','approved')),
    joined_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (soup_id, user_id)
);

CREATE TABLE follows (
    user_id    BIGINT NOT NULL REFERENCES users (id),
    soup_id    BIGINT NOT NULL REFERENCES soups (id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, soup_id)
);

CREATE TABLE posts (
    id               BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    soup_id          BIGINT NOT NULL REFERENCES soups (id),
    type             TEXT NOT NULL CHECK (type IN ('regular','link','quote','image','video','file','audio','review','event')),
    body             JSONB NOT NULL DEFAULT '{}',
    tags             TEXT[] NOT NULL DEFAULT '{}',
    privacy          TEXT NOT NULL DEFAULT 'everyone' CHECK (privacy IN ('everyone','friends','stealth')),
    nsfw             BOOLEAN NOT NULL DEFAULT FALSE,
    origin_id        BIGINT REFERENCES posts (id),
    reposted_via_id  BIGINT REFERENCES posts (id),
    reacts_to_post_id BIGINT REFERENCES posts (id),
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    edited_at        TIMESTAMPTZ,
    deleted_at       TIMESTAMPTZ,
    CONSTRAINT posts_repost_refs CHECK (origin_id IS NULL OR reposted_via_id IS NOT NULL),
    CONSTRAINT posts_reaction_is_text CHECK (reacts_to_post_id IS NULL OR type = 'regular')
);

CREATE TABLE assets (
    id      BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    post_id BIGINT NOT NULL REFERENCES posts (id),
    key     TEXT NOT NULL UNIQUE,
    mime    TEXT NOT NULL,
    width   INTEGER,
    height  INTEGER,
    bytes   BIGINT NOT NULL CHECK (bytes > 0 AND bytes <= 10485760)
);

CREATE TABLE imports (
    id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    soup_id        BIGINT NOT NULL REFERENCES soups (id),
    feed_url       TEXT NOT NULL,
    interval_min   INTEGER NOT NULL CHECK (interval_min >= 15),
    last_run_at    TIMESTAMPTZ
);

CREATE TABLE invite_codes (
    code       TEXT PRIMARY KEY,
    created_by BIGINT NOT NULL REFERENCES users (id),
    max_uses   INTEGER NOT NULL DEFAULT 1 CHECK (max_uses > 0),
    uses       INTEGER NOT NULL DEFAULT 0 CHECK (uses <= max_uses)
);

CREATE TABLE email_addresses (
    soup_id    BIGINT NOT NULL REFERENCES soups (id),
    secret     TEXT NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (soup_id, secret)
);

CREATE TABLE reports (
    id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    post_id    BIGINT NOT NULL REFERENCES posts (id),
    reporter   BIGINT NOT NULL REFERENCES users (id),
    reason     TEXT NOT NULL CHECK (reason IN ('spam','nsfw-unflagged','harassment','other')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_at TIMESTAMPTZ
);

-- Keyset feed index: WHERE soup_id = ? AND (created_at, id) < (?, ?)
CREATE INDEX posts_soup_keyset ON posts (soup_id, created_at DESC, id DESC);
-- Repost chain traversal and reaction lookup
CREATE INDEX posts_origin ON posts (origin_id) WHERE origin_id IS NOT NULL;
CREATE INDEX posts_reposted_via ON posts (reposted_via_id) WHERE reposted_via_id IS NOT NULL;
CREATE INDEX posts_reacts_to ON posts (reacts_to_post_id) WHERE reacts_to_post_id IS NOT NULL;
CREATE INDEX posts_follow_feed ON posts (created_at DESC, id DESC) WHERE deleted_at IS NULL;
-- Tag and full-text search
CREATE INDEX posts_tags_gin ON posts USING gin (tags);
CREATE INDEX posts_fts_gin ON posts USING gin (to_tsvector('simple', body->>'description'));
-- Follows feed join
CREATE INDEX follows_soup ON follows (soup_id);
-- Moderation queue
CREATE INDEX reports_unresolved ON reports (created_at) WHERE resolved_at IS NULL;
"""

_DDL_TABLE_RE = re.compile(r"CREATE TABLE (\w+)\s*\((.*?)\n\);", re.DOTALL)
_DDL_INDEX_RE = re.compile(r"CREATE (UNIQUE )?INDEX (\w+) ON (\w+)(?: USING \w+)? \(([^)]+)\)", re.DOTALL)
_DDL_FK_RE = re.compile(r"FOREIGN KEY \((\w+)\) REFERENCES (\w+) \((\w+)\)")
_CONSTRAINT_LINE_PREFIX = ("CONSTRAINT", "PRIMARY KEY", "FOREIGN KEY", "UNIQUE", "CHECK")


def parse_ddl(ddl: str) -> dict:
    tables: dict[str, list[str]] = {}
    for m in _DDL_TABLE_RE.finditer(ddl):
        name, body = m.group(1), m.group(2)
        cols = []
        for line in body.splitlines():
            line = line.strip().rstrip(",")
            if not line or line.startswith("--"):
                continue
            if line.startswith(_CONSTRAINT_LINE_PREFIX):
                continue
            cols.append(line.split()[0])
        tables[name] = cols
    return tables


_DDL_COLREF_RE = re.compile(r"^\s*(?!CONSTRAINT)(\w+)\s+\w+[^,\n]*?\sREFERENCES (\w+) \((\w+)\)", re.M)


def validate_ddl(ddl: str) -> list[str]:
    """Structural consistency checks on the canonical DDL (empty = valid).

    Audit fix S8: column-level `col TYPE REFERENCES t (c)` foreign keys are
    validated too, not just CONSTRAINT-style FOREIGN KEY clauses (the first
    validator silently ignored all 15 column-level foreign keys).
    """
    errors: list[str] = []
    tables = parse_ddl(ddl)

    for m in _DDL_FK_RE.finditer(ddl):
        col, ref_table, ref_col = m.groups()
        owner = _table_of_line(ddl, m.start())
        if ref_table not in tables:
            errors.append(f"FK {owner}.{col} -> missing table {ref_table}")
        elif ref_col not in tables[ref_table]:
            errors.append(f"FK {owner}.{col} -> {ref_table}.{ref_col} has no such column")
        if owner not in tables or col not in tables[owner]:
            errors.append(f"FK on {owner}.{col}: column not found")

    for m in _DDL_COLREF_RE.finditer(ddl):
        col, ref_table, ref_col = m.groups()
        owner = _table_of_line(ddl, m.start())
        if ref_table not in tables:
            errors.append(f"FK {owner}.{col} -> missing table {ref_table}")
        elif ref_col not in tables[ref_table]:
            errors.append(f"FK {owner}.{col} -> {ref_table}.{ref_col} has no such column")
        if owner not in tables or col not in tables[owner]:
            errors.append(f"FK on {owner}.{col}: column not found")

    for m in _DDL_INDEX_RE.finditer(ddl):
        _, _, table, cols = m.group(1), m.group(2), m.group(3), m.group(4)
        if table not in tables:
            errors.append(f"index {m.group(2)} on missing table {table}")
            continue
        for coldef in cols.split(","):
            expr = coldef.strip()
            # skip expression indexes (to_tsvector(...), body->>'x') and
            # anything that is not a plain column reference
            if "(" in expr or "->" in expr or "'" in expr:
                continue
            col = expr.split()[0]
            if col not in tables[table]:
                errors.append(f"index {m.group(2)}: {table}.{col} has no such column")
    return errors


def _table_of_line(ddl: str, pos: int) -> str:
    last = None
    for m in _DDL_TABLE_RE.finditer(ddl):
        if m.start() < pos:
            last = m.group(1)
    return last or "?"


# SQLite mirror: same tables/columns, portable types. A test asserts that this
# mirror cannot drift from the canonical DDL. Used for integration tests only.
SQLITE_SCHEMA = """
CREATE TABLE users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    language TEXT NOT NULL DEFAULT 'en',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    invited_by INTEGER REFERENCES users (id)
);
CREATE TABLE soups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_user_id INTEGER NOT NULL REFERENCES users (id),
    slug TEXT NOT NULL UNIQUE CHECK (length(slug) BETWEEN 1 AND 35),
    title TEXT NOT NULL DEFAULT '',
    description_html TEXT NOT NULL DEFAULT '',
    avatar_key TEXT,
    skin_preset TEXT NOT NULL DEFAULT 'black-pink',
    custom_css TEXT,
    privacy TEXT NOT NULL DEFAULT 'everyone',
    is_group INTEGER NOT NULL DEFAULT 0,
    group_privacy TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE memberships (
    soup_id INTEGER NOT NULL REFERENCES soups (id),
    user_id INTEGER NOT NULL REFERENCES users (id),
    role TEXT NOT NULL,
    joined_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (soup_id, user_id)
);
CREATE TABLE follows (
    user_id INTEGER NOT NULL REFERENCES users (id),
    soup_id INTEGER NOT NULL REFERENCES soups (id),
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (user_id, soup_id)
);
CREATE TABLE posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    soup_id INTEGER NOT NULL REFERENCES soups (id),
    type TEXT NOT NULL,
    body TEXT NOT NULL DEFAULT '{}',
    tags TEXT NOT NULL DEFAULT '[]',
    privacy TEXT NOT NULL DEFAULT 'everyone',
    nsfw INTEGER NOT NULL DEFAULT 0,
    origin_id INTEGER REFERENCES posts (id),
    reposted_via_id INTEGER REFERENCES posts (id),
    reacts_to_post_id INTEGER REFERENCES posts (id),
    created_at TEXT NOT NULL,
    edited_at TEXT,
    deleted_at TEXT
);
CREATE TABLE assets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id INTEGER NOT NULL REFERENCES posts (id),
    key TEXT NOT NULL UNIQUE,
    mime TEXT NOT NULL,
    width INTEGER,
    height INTEGER,
    bytes INTEGER NOT NULL
);
CREATE TABLE imports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    soup_id INTEGER NOT NULL REFERENCES soups (id),
    feed_url TEXT NOT NULL,
    interval_min INTEGER NOT NULL CHECK (interval_min >= 15),
    last_run_at TEXT
);
CREATE TABLE invite_codes (
    code TEXT PRIMARY KEY,
    created_by INTEGER NOT NULL REFERENCES users (id),
    max_uses INTEGER NOT NULL DEFAULT 1 CHECK (max_uses > 0),
    uses INTEGER NOT NULL DEFAULT 0 CHECK (uses <= max_uses)
);
CREATE TABLE email_addresses (
    soup_id INTEGER NOT NULL REFERENCES soups (id),
    secret TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (soup_id, secret)
);
CREATE TABLE reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id INTEGER NOT NULL REFERENCES posts (id),
    reporter INTEGER NOT NULL REFERENCES users (id),
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    resolved_at TEXT
);
CREATE INDEX posts_soup_keyset ON posts (soup_id, created_at DESC, id DESC);
CREATE INDEX posts_origin ON posts (origin_id);
CREATE INDEX posts_reposted_via ON posts (reposted_via_id);
CREATE INDEX posts_reacts_to ON posts (reacts_to_post_id);
CREATE INDEX posts_follow_feed ON posts (created_at DESC, id DESC) WHERE deleted_at IS NULL;
CREATE INDEX follows_soup ON follows (soup_id);
CREATE INDEX reports_unresolved ON reports (created_at) WHERE resolved_at IS NULL;
-- Not mirrored (PostgreSQL-only): posts_tags_gin, posts_fts_gin (GIN indexes).
"""


# ---------------------------------------------------------------------------
# 11. downsouper JSON import (community migration format)
# ---------------------------------------------------------------------------

def _first_src(content: dict, *keys: str) -> str | None:
    """First media src from downsouper content lists (video/audio/images/files)."""
    for key in keys:
        v = content.get(key)
        if isinstance(v, list) and v:
            first = v[0]
            if isinstance(first, dict) and "src" in first:
                return first["src"]
            if isinstance(first, str):
                return first
    return None


def _src_list(value) -> list[str]:
    """Normalize a downsouper media list (strings or {'src': ...} dicts)."""
    out: list[str] = []
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict) and "src" in item:
                out.append(item["src"])
            elif isinstance(item, str):
                out.append(item)
    return out


def _downsouper_body(kind: str, content: dict, post_id) -> dict:
    """Map one downsouper post's content to a contract-valid soup++ body.

    Raises on unmappable kinds (we refuse silent data loss) and on media kinds
    whose media source is missing (a body without its media would violate the
    post contract; refusing beats emitting an invalid post). Every body this
    function returns MUST satisfy validate_post(kind, body); enforced by
    DownsouperImportTests.test_all_kinds_satisfy_contracts.
    """
    body_text = content.get("body")
    if kind == "image":
        imgs = _src_list(content.get("full_res_images")) or _src_list(content.get("images"))
        if not imgs:
            raise ValueError(f"image post {post_id} has no image source: refusing import")
        return {"url": imgs[0], "description": body_text}
    if kind == "quote":
        return {"quote": (body_text or "").strip(), "source": content.get("cite", "")}
    if kind == "regular":
        return {"title": None, "body": body_text}
    if kind == "link":
        return {"url": content.get("url") or _first_src(content, "link"),
                "caption": None, "description": body_text}
    if kind == "video":
        url = _first_src(content, "video")
        if not url:
            raise ValueError(f"video post {post_id} has no video source: refusing import")
        return {"url": url, "description": body_text}
    if kind == "audio":
        src = _first_src(content, "audio")
        if not src:
            raise ValueError(f"audio post {post_id} has no audio source: refusing import")
        return {"file": src, "description": body_text}
    if kind == "file":
        url = _first_src(content, "file")
        if not url:
            raise ValueError(f"file post {post_id} has no file source: refusing import")
        return {"url": url, "description": body_text}
    if kind == "review":
        return {"review": (body_text or "").strip(), "title": content.get("title")}
    if kind == "event":
        return {"title": content.get("title"), "description": body_text,
                "location": content.get("location")}
    raise ValueError(f"unmappable post kind in {post_id}: refusing import")


def _import_post(p: dict) -> dict:
    """Map one downsouper post record to a soup++ import row (raises on refusal)."""
    kind = p.get("kind")
    body = _downsouper_body(kind, p.get("content", {}), p.get("id"))
    sources = p.get("source", [])
    original = p.get("original_post")
    return {
        "external_id": p.get("id"),
        "type": kind,
        "body": body,
        "created_at": p.get("timestamp"),
        "is_repost": bool(p.get("is_repost")),
        "is_reaction": bool(p.get("is_reaction")),
        "origin_author": sources[0].get("author") if sources else None,
        "direct_author": sources[-1].get("author") if sources else None,
        "reacts_to_permalink": (original.get("url")
                                if p.get("is_reaction") and isinstance(original, dict) else None),
        "permalink": p.get("permalink"),
    }


def import_downsouper(doc: dict) -> list[dict]:
    """Normalize a downsouper dump {chunk: {"posts": [...]}} into soup++ posts.

    Real-world fixtures (from the public downsouper README) are used in tests.
    Raises on posts that cannot be mapped (we refuse silent data loss).
    """
    out: list[dict] = []
    for chunk in doc.values():
        if not isinstance(chunk, dict):
            continue
        for p in chunk.get("posts", []):
            out.append(_import_post(p))
    return out


def import_downsouper_report(doc: dict) -> dict:
    """Migration-pipeline mode (design doc 14.3): never abort the whole dump.

    Returns {"posts": [...], "skipped": [{"external_id", "kind", "reason"}],
    "counts_by_type": {type: count}}. Unmappable posts are skipped with a
    reason for the user-acknowledged import report; nothing is dropped
    silently and nothing is mapped to a contract-invalid body.
    """
    posts: list[dict] = []
    skipped: list[dict] = []
    for chunk in doc.values():
        if not isinstance(chunk, dict):
            continue
        for p in chunk.get("posts", []):
            try:
                posts.append(_import_post(p))
            except ValueError as exc:
                skipped.append({"external_id": p.get("id"),
                                "kind": p.get("kind"),
                                "reason": str(exc)})
    counts: dict[str, int] = {}
    for post in posts:
        counts[post["type"]] = counts.get(post["type"], 0) + 1
    return {"posts": posts, "skipped": skipped, "counts_by_type": counts}


DOWNSOUPER_FIXTURE = {
    "chunk_1": {"posts": [
        {
            "kind": "image",
            "source": [
                {"url": "https://parkaboy.soup.io/post/656261571/Image", "author": "parkaboy"},
                {"url": "https://kundel.soup.io/post/658268509/Image", "author": "kundel"},
            ],
            "permalink": "https://ikari.soup.io/post/658270875/Image",
            "title": "(Image)",
            "is_repost": True,
            "id": "post658270875",
            "timestamp": "Jun 20 2018 12:48:37 UTC",
            "content": {
                "full_res_images": ["https://asset.soup.io/asset/14385/6111_ca55.jpeg"],
                "images": [{"width": 539, "src": "https://asset.soup.io/asset/14385/6111_ca55.jpeg",
                            "ratio": 0.947, "height": 569}],
            },
        },
        {
            "kind": "quote",
            "source": [{"url": "https://fajnychnielubie.soup.io/post/658082306/I-write-differently",
                        "author": "fajnychnielubie"}],
            "is_repost": True,
            "timestamp": "Jun 19 2018 10:25:45 UTC",
            "content": {
                "images": [],
                "body": " I write differently from what I speak, I speak differently from what I think,\n",
                "cite": "\u2014 Kafka, Letters to Ottla and the Family",
            },
        },
        {
            "kind": "regular",
            "permalink": "https://ikari.soup.io/post/679864405/let-me-just-lay-here-with-the",
            "author": "ikari",
            "id": "post679864405",
            "original_post": {"url": "https://my-great-inspirations.soup.io/post/676707442/Image",
                              "author": "my-great-inspirations"},
            "timestamp": "Feb 05 2020 21:06:00 UTC",
            "content": {"body": " let me just... lay here... with the books\n", "images": []},
            "is_reaction": True,
        },
    ]},
}


# ---------------------------------------------------------------------------
# 12. Mutation gate (doc 13.1/13.4: 13 targeted mutants, all must be killed)
# ---------------------------------------------------------------------------

MUTANTS: list[dict] = [
    # Each mutant is a single, uniquely-anchored source change that simulates a
    # real regression. `old` must occur exactly once in this file (pinned by
    # AuditHardeningTests.test_mutant_definitions). Enumerated in doc Appendix G.
    {"id": "M1", "name": "keyset-cursor-inclusive",
     "description": "cursor filter < becomes <= (duplicate at every page boundary)",
     "old": "window = [t for t in ordered if (t[0], t[1]) < cursor]",
     "new": "window = [t for t in ordered if (t[0], t[1]) <= cursor]"},
    {"id": "M2", "name": "upload-limit-off-by-one",
     "description": "exact-10-MiB attachments rejected (> becomes >=)",
     "old": "if a.size > UPLOAD_LIMIT_BYTES:",
     "new": "if a.size >= UPLOAD_LIMIT_BYTES:"},
    {"id": "M3", "name": "broken-chain-check-removed",
     "description": "broken repost links raise KeyError instead of ValueError",
     "old": "        if cur not in posts:\n"
            "            raise ValueError(f\"broken repost chain: post {cur} missing\")\n"
            "        seen.add(cur)",
     "new": "        seen.add(cur)"},
    {"id": "M4", "name": "attribution-format-swapped",
     "description": "two-hop attribution line renders fields in wrong order",
     "old": "    return f\"reposted from {direct} via {origin}\"",
     "new": "    return f\"reposted via {origin} from {direct}\""},
    {"id": "M5", "name": "friends-privacy-inverted",
     "description": "friends visibility check inverted",
     "old": "        return author_follows_viewer",
     "new": "        return not author_follows_viewer"},
    {"id": "M6", "name": "anonymous-repost-allowed",
     "description": "login requirement removed from can_repost",
     "old": "    if viewer.user_id is None:\n"
            "        return False\n"
            "    return post_privacy == \"everyone\" and can_view_post(",
     "new": "    if False:\n"
            "        return False\n"
            "    return post_privacy == \"everyone\" and can_view_post("},
    {"id": "M7", "name": "window-eviction-off-by-one",
     "description": "DOM window keeps one page too many (eviction broken)",
     "old": "    first = max(0, page_index - keep_pages + 1) * page_size",
     "new": "    first = max(0, page_index - keep_pages) * page_size"},
    {"id": "M8", "name": "tag-comma-precedence-removed",
     "description": "tags always whitespace-split (soup doc contradiction resurfaces)",
     "old": "    if \",\" in raw:",
     "new": "    if False:"},
    {"id": "M9", "name": "required-index-deleted",
     "description": "posts_origin index dropped from the canonical DDL",
     "old": "CREATE INDEX posts_origin ON posts (origin_id) WHERE origin_id IS NOT NULL;\n",
     "new": ""},
    {"id": "M10", "name": "r2-free-tier-unsubtracted",
     "description": "R2 free 10 GB no longer subtracted from the bill",
     "old": "    billable_gb = max(0.0, media_gb - PRICES_EUR[\"r2_free_gb\"])",
     "new": "    billable_gb = media_gb"},
    {"id": "M11", "name": "video-host-check-removed",
     "description": "video-site detection removed (YouTube links become link posts)",
     "old": "    video_urls = [u for u in urls if _host_of(u) in VIDEO_URL_HOSTS]",
     "new": "    video_urls = []"},
    {"id": "M12", "name": "quote-source-dropped",
     "description": "importer drops the quote citation",
     "old": "        return {\"quote\": (body_text or \"\").strip(), \"source\": content.get(\"cite\", \"\")}",
     "new": "        return {\"quote\": (body_text or \"\").strip(), \"source\": \"\"}"},
    {"id": "M13", "name": "column-level-fk-unvalidated",
     "description": "DDL validator stops checking column-level REFERENCES foreign keys",
     "old": "    for m in _DDL_COLREF_RE.finditer(ddl):",
     "new": "    for m in _DDL_COLREF_RE.finditer(\"\"):"},
]


def _mutant_target_source(source: str) -> str:
    """The spec source with the MUTANTS definition block removed.

    Mutant anchors are quoted inside MUTANTS itself, so uniqueness and
    replacement must be judged on the code region only.
    """
    start = source.index("MUTANTS: list[dict] = [")
    end = source.index("def apply_mutant")
    return source[:start] + source[end:]


def apply_mutant(source: str, mutant: dict) -> str:
    """Apply one mutant to the spec source. Refuses ambiguous anchors."""
    start = source.index("MUTANTS: list[dict] = [")
    end = source.index("def apply_mutant")
    regions = [source[:start], source[start:end], source[end:]]
    counts = (regions[0].count(mutant["old"]), regions[2].count(mutant["old"]))
    if sum(counts) != 1:
        raise ValueError(f"mutant {mutant['id']} anchor is not unique in source")
    idx = 0 if counts[0] == 1 else 2
    regions[idx] = regions[idx].replace(mutant["old"], mutant["new"], 1)
    return "".join(regions)


def run_mutants() -> str:
    """Mutation gate: each mutant must make the suite fail (be killed).

    A kill only counts when the mutated module imports and the suite actually
    runs and fails; a crash before the unittest banner is a harness error and
    fails the gate (a vacuous kill is worse than no gate).
    """
    import subprocess
    import tempfile

    with open(os.path.abspath(__file__), encoding="utf-8") as fh:
        source = fh.read()
    lines = [f"-- mutation gate: {len(MUTANTS)} mutants, suite must kill all --"]
    killed = 0
    for m in MUTANTS:
        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False,
                                         encoding="utf-8") as tf:
            tf.write(apply_mutant(source, m))
            tmp = tf.name
        try:
            env = dict(os.environ, SOUP_PP_MUTANT_RUN="1")
            proc = subprocess.run([sys.executable, tmp], capture_output=True,
                                 text=True, timeout=300, env=env)
            out = proc.stdout + proc.stderr
            suite_ran = "Ran " in out and "FAILED" in out
            if suite_ran and proc.returncode != 0:
                killed += 1
                verdict = "killed"
            elif proc.returncode == 0:
                verdict = "SURVIVED"
            else:
                verdict = "ERROR (mutated module crashed before tests ran)"
        finally:
            os.unlink(tmp)
        lines.append(f"{m['id']:>4} {m['name']:<30} {verdict}")
    lines.append(f"{killed}/{len(MUTANTS)} killed")
    return "\n".join(lines)


# ===========================================================================
# Tests
# ===========================================================================

class TagParsingTests(unittest.TestCase):
    def test_comma_separated(self):
        self.assertEqual(parse_tags("first tag, second tag"), ["first tag", "second tag"])

    def test_whitespace_separated(self):
        self.assertEqual(parse_tags("xkcd comic"), ["xkcd", "comic"])

    def test_mixed_uses_comma_precedence(self):
        # soup's own doc example ("first tag, second tag") contradicts its
        # "no mixed separators" rule; comma precedence resolves it.
        self.assertEqual(parse_tags("a b,c d"), ["a b", "c d"])
        self.assertEqual(parse_tags("first tag, second tag, 3rd tag"),
                         ["first tag", "second tag", "3rd tag"])

    def test_comma_space_after_ok(self):
        self.assertEqual(parse_tags("a, b, c"), ["a", "b", "c"])

    def test_empty(self):
        self.assertEqual(parse_tags(""), [])
        self.assertEqual(parse_tags("   "), [])


class ApiExampleTests(unittest.TestCase):
    def test_examples_satisfy_post_contracts(self):
        for name, ex in API_EXAMPLES.items():
            errs = validate_post(ex["type"], ex["body"])
            self.assertEqual(errs, [], f"{name}: {errs}")

    def test_example_tags_parse(self):
        for name, ex in API_EXAMPLES.items():
            tags = parse_tags(ex["tags"])
            self.assertTrue(all(t and not t.isspace() for t in tags), name)

    def test_example_cursors_decode(self):
        for cursor in (encode_cursor(1_700_000_000_000_000, 42),
                       encode_cursor(0, 1)):
            us, pid = decode_cursor(cursor)
            self.assertTrue(us >= 0 and pid >= 0)

class PostContractTests(unittest.TestCase):
    def test_all_types_have_contracts(self):
        self.assertEqual(set(POST_TYPES),
                         {"regular", "link", "quote", "image", "video", "file",
                          "audio", "review", "event"})

    def test_mvp_subset(self):
        self.assertTrue(MVP_POST_TYPES <= set(POST_TYPES))
        self.assertEqual(MVP_POST_TYPES ^ set(POST_TYPES), {"review", "event"})

    def test_image_requires_url_or_file(self):
        errs = validate_post("image", {"description": "no media"})
        self.assertEqual(len(errs), 1)
        self.assertIn("requires one of", errs[0])

    def test_valid_image(self):
        self.assertEqual(validate_post("image", {"url": "http://x/y.png"}), [])

    def test_unknown_field_rejected(self):
        errs = validate_post("regular", {"title": "t", "bogus": 1})
        self.assertTrue(any("bogus" in e for e in errs))

    def test_review_rating_bounds(self):
        self.assertEqual(validate_post("review", {"rating": 5}), [])
        for bad in (-1, 6, "3", 3.5, True):
            self.assertTrue(validate_post("review", {"rating": bad}), bad)

    def test_event_rfc2822(self):
        ok = {"start_date": "Tue, 01 Apr 2014 22:00:42 +0200"}
        self.assertEqual(validate_post("event", ok), [])
        bad = {"start_date": "2014-04-01T22:00:42+02:00"}
        self.assertTrue(validate_post("event", bad))

    def test_upload_limit_parity(self):
        self.assertEqual(UPLOAD_LIMIT_BYTES, 10485760)  # soup API feature flag


class EmailClassifierTests(unittest.TestCase):
    def _m(self, subject="", body="", atts=()):
        return InboundEmail(subject, body, list(atts))

    def test_image_attachments(self):
        d = classify_email(self._m("my cats", "hi",
                                   [Attachment("a.png", "image/png", 1000),
                                    Attachment("b.jpg", "image/jpeg", 2000)]))
        self.assertIsNone(d.error)
        self.assertEqual([p["type"] for p in d.posts], ["image", "image"])
        self.assertEqual(d.posts[0]["body"]["description"], "my cats")

    def test_mp3_gets_audio_post(self):
        d = classify_email(self._m("song", "",
                                   [Attachment("x.mp3", "audio/mpeg", 4000000)]))
        self.assertEqual(d.posts[0]["type"], "audio")
        self.assertIn("player widget", "".join(d.notes))

    def test_other_file(self):
        d = classify_email(self._m("doc", "", [Attachment("a.pdf", "application/pdf", 5000)]))
        self.assertEqual(d.posts[0]["type"], "file")

    def test_quote_from_subject(self):
        d = classify_email(self._m("Quote from Kafka", "ein komment"))
        p = d.posts[0]
        self.assertEqual((p["type"], p["body"]["source"]), ("quote", "Kafka"))
        self.assertEqual(p["body"]["quote"], "ein komment")

    def test_youtube_link_becomes_video(self):
        d = classify_email(self._m("cool", "see this\nhttps://www.youtube.com/watch?v=abc\nbye"))
        self.assertEqual(d.posts[0]["type"], "video")
        self.assertEqual(d.posts[0]["body"]["url"], "https://www.youtube.com/watch?v=abc")
        self.assertEqual(d.posts[0]["body"]["description"], "cool")

    def test_plain_link(self):
        d = classify_email(self._m("A title", "intro\nhttp://example.com/page\nrest of body"))
        p = d.posts[0]
        self.assertEqual(p["type"], "link")
        self.assertEqual(p["body"]["caption"], "A title")
        self.assertEqual(p["body"]["url"], "http://example.com/page")
        self.assertIn("rest of body", p["body"]["description"])

    def test_plain_text_fallback(self):
        d = classify_email(self._m("Hello", "just text"))
        self.assertEqual(d.posts[0]["type"], "regular")
        self.assertEqual(d.posts[0]["body"]["title"], "Hello")

    def test_oversize_attachment_rejected(self):
        d = classify_email(self._m("big", "", [Attachment("huge.png", "image/png", UPLOAD_LIMIT_BYTES + 1)]))
        self.assertIsNotNone(d.error)
        self.assertEqual(d.posts, [])

    def test_video_beats_plain_link(self):
        d = classify_email(self._m("s", "https://vimeo.com/123\nhttp://example.com"))
        self.assertEqual(d.posts[0]["type"], "video")

    def test_quote_subject_beats_links(self):
        d = classify_email(self._m("quote from someone", "http://example.com"))
        self.assertEqual(d.posts[0]["type"], "quote")


class CursorTests(unittest.TestCase):
    def test_roundtrip(self):
        for us, pid in [(0, 1), (1700000000000000, 999999), (2**53, 7)]:
            self.assertEqual(decode_cursor(encode_cursor(us, pid)), (us, pid))

    def test_malformed_cursor(self):
        for bad in ("", "!!!", "a:b", "not-base64-$$$"):
            with self.assertRaises(ValueError):
                decode_cursor(bad)


class FeedPaginationTests(unittest.TestCase):
    def _items(self, n, seed=7):
        rng = random.Random(seed)
        return [(rng.randrange(10**12), i, f"p{i}") for i in range(n)]

    def test_full_walk_matches_sorted_snapshot(self):
        items = self._items(500)
        cursor, seen = None, []
        while True:
            page, cursor = keyset_page(items, cursor, 17)
            seen.extend(t[2] for t in page)
            if cursor is None:
                break
        expected = [t[2] for t in sorted(items, key=lambda t: (t[0], t[1]), reverse=True)]
        self.assertEqual(seen, expected)

    def test_stable_under_concurrent_newer_inserts(self):
        items = self._items(200)
        snapshot = sorted(items, key=lambda t: (t[0], t[1]), reverse=True)
        expected = [t[2] for t in snapshot]
        cursor, seen, inserted = None, [], 0
        while True:
            page, cursor = keyset_page(items, cursor, 10)
            seen.extend(t[2] for t in page)
            # new posts arrive while the user scrolls (newer than everything)
            if inserted < 5:
                items.append((max(t[0] for t in items) + 1, 10**6 + inserted, f"new{inserted}"))
                inserted += 1
            if cursor is None:
                break
        self.assertEqual(seen, expected)          # no dups, no gaps, no new items
        self.assertEqual(len(seen), len(set(seen)))

    def test_page_never_exceeds_limit(self):
        items = self._items(100)
        page, _ = keyset_page(items, None, 5)
        self.assertEqual(len(page), 5)


class AttributionTests(unittest.TestCase):
    def setUp(self):
        # Real chain from the downsouper fixture: parkaboy -> kundel -> ikari
        self.posts = {
            1: {"reposted_via": None, "soup": "parkaboy"},
            2: {"reposted_via": 1, "soup": "kundel"},
            3: {"reposted_via": 2, "soup": "ikari"},
        }

    def test_chain_order(self):
        self.assertEqual(attribution_chain(3, self.posts), [1, 2])  # origin, direct

    def test_render_two_hop(self):
        line = render_attribution(attribution_chain(3, self.posts), self.posts)
        self.assertEqual(line, "reposted from kundel via parkaboy")

    def test_render_direct_repost(self):
        self.assertEqual(render_attribution(attribution_chain(2, self.posts), self.posts),
                         "reposted from parkaboy")

    def test_original_has_no_attribution(self):
        self.assertIsNone(render_attribution(attribution_chain(1, self.posts), self.posts))

    def test_cycle_detected(self):
        bad = {1: {"reposted_via": 2, "soup": "a"}, 2: {"reposted_via": 1, "soup": "b"}}
        with self.assertRaises(ValueError):
            attribution_chain(1, bad)

    def test_broken_chain_detected(self):
        bad = {1: {"reposted_via": 99, "soup": "a"}}
        with self.assertRaises(ValueError):
            attribution_chain(1, bad)

    def test_three_hop_render(self):
        posts = {
            1: {"reposted_via": None, "soup": "o"},
            2: {"reposted_via": 1, "soup": "h1"},
            3: {"reposted_via": 2, "soup": "h2"},
            4: {"reposted_via": 3, "soup": "me"},
        }
        self.assertEqual(render_attribution(attribution_chain(4, posts), posts),
                         "reposted from h2 via o (+1 hops)")


class PrivacyTests(unittest.TestCase):
    def test_matrix(self):
        author, friend, stranger, anon = 1, 2, 3, None
        cases = [
            # (soup_privacy, post_privacy, viewer, author_follows_viewer, expected)
            ("everyone", "everyone", anon, False, True),
            ("everyone", "friends", anon, False, False),
            ("everyone", "stealth", anon, False, False),
            ("everyone", "friends", friend, True, True),   # author follows viewer
            ("everyone", "friends", stranger, False, False),
            ("everyone", "friends", author, False, True),  # author sees own
            ("everyone", "stealth", author, False, True),
            ("everyone", "stealth", friend, True, False),
            ("stealth", "everyone", friend, True, False),   # stealth soup gates all
            ("stealth", "everyone", author, False, True),
        ]
        for soup_p, post_p, viewer_id, follows, expected in cases:
            v = Viewer(viewer_id)
            got = can_view_post(post_p, soup_p, author, v, follows)
            self.assertEqual(got, expected, f"{soup_p}/{post_p}/viewer={viewer_id}")

    def test_repost_only_everyone(self):
        self.assertTrue(can_repost("everyone", "everyone", 1, Viewer(2), False))
        self.assertFalse(can_repost("friends", "everyone", 1, Viewer(2), True))
        # audit fix: anonymous viewers cannot repost (reposting creates content)
        self.assertFalse(can_repost("everyone", "everyone", 1, Viewer(None), False))
        # stealth soups gate reposting too
        self.assertFalse(can_repost("everyone", "stealth", 1, Viewer(2), False))


class WindowingTests(unittest.TestCase):
    def test_window_bounded(self):
        w = dom_window(page_index=100, page_size=10, keep_pages=3, total_posts=5000)
        self.assertLessEqual(len(w), 3 * 10)
        self.assertIn(100 * 10, w)  # current page start index present

    def test_window_at_start(self):
        w = dom_window(0, 10, 3, 95)
        self.assertEqual(w, list(range(0, 10)))

    def test_window_at_end(self):
        w = dom_window(9, 10, 3, 95)
        self.assertEqual(w, list(range(70, 95)))

    def test_scroll_forward_evicts(self):
        w1 = set(dom_window(5, 10, 3, 1000))
        w2 = set(dom_window(6, 10, 3, 1000))
        self.assertEqual(len(w1 & w2), 2 * 10)  # overlap exactly keep_pages-1 pages
        self.assertEqual(min(w2 - w1), 60)

    def test_invalid_args(self):
        for args in [(0, 0, 3, 10), (0, 10, 0, 10)]:
            with self.assertRaises(ValueError):
                dom_window(*args)


class TrafficModelTests(unittest.TestCase):
    def test_soup_peak_capacity(self):
        m = traffic_model(visits_per_month=1_000_000, pv_per_visit=15,
                          peak_factor=10, workers=16, render_seconds=0.05)
        # 1e6 visits * 15 pv / 2_592_000 s = 5.787 avg rps
        self.assertAlmostEqual(m["avg_rps"], 5.79, places=2)
        self.assertEqual(m["capacity_rps"], 320.0)
        self.assertGreater(m["headroom"], 5.0)

    def test_year1(self):
        m = traffic_model(visits_per_month=150_000, pv_per_visit=12,
                          peak_factor=10, workers=4, render_seconds=0.05)
        self.assertLess(m["peak_rps"], m["capacity_rps"])
        self.assertGreater(m["headroom"], 5.0)


class StorageCostTests(unittest.TestCase):
    def test_heavy_user_anchor(self):
        # 21.5k posts, 40% media, 0.9 MB/media -> ~7.6 GiB modelled
        # (the real full-res dump was 19 GiB; the doc states both bounds)
        sm = storage_model(1, per_user=[21500])
        self.assertEqual(sm["total_posts"], 21500)
        self.assertAlmostEqual(sm["media_gb"], 21500 * 0.4 * 0.9 / 1024, places=1)

    def test_deterministic(self):
        a = storage_model(500)
        b = storage_model(500)
        self.assertEqual(a, b)

    def test_year1_cost(self):
        c = monthly_cost(n_users=10_000, visits_per_month=150_000,
                         pv_per_visit=12, split_app_db=False)
        self.assertLess(c["total_eur"], 60.0, c)
        self.assertLess(c["eur_per_user_month"], 0.01)

    def test_peak_cost(self):
        c = monthly_cost(n_users=70_000, visits_per_month=1_000_000,
                         pv_per_visit=15, split_app_db=True)
        self.assertLess(c["total_eur"], 500.0, c)
        self.assertLess(c["eur_per_user_month"], 0.01)
        self.assertLess(c["vs_soup_2020_pct"], 5.0)

    def test_storagebox_tiering(self):
        self.assertEqual(_storagebox_for(0)[0], "BX11/1TB")
        self.assertEqual(_storagebox_for(4000)[0], "BX21/5TB")
        self.assertEqual(_storagebox_for(9000)[0], "BX31/10TB")
        self.assertEqual(_storagebox_for(19000)[0], "BX41/20TB")

    def test_storagebox_shards_beyond_20tb(self):
        name, price = _storagebox_for(45000)
        self.assertEqual(name, "3x BX41/20TB")
        self.assertAlmostEqual(price, 3 * 40.60, places=2)


class ExportTests(unittest.TestCase):
    def test_heavy_user_export(self):
        e = export_estimate(21501)
        self.assertGreater(e["total_gb"], 7.0)
        self.assertLess(e["minutes_at_throughput"], 20.0)

    def test_json_anchor(self):
        # 48 MiB JSON for 21.5k posts ~ 2.2-2.3 KB/post
        e = export_estimate(21501, mb_per_post_media_avg=0.0)
        self.assertAlmostEqual(e["json_gb"], 21501 * 2.2 / 1024 / 1024, places=2)


class DDLTests(unittest.TestCase):
    def test_ddl_consistency(self):
        errs = validate_ddl(POSTGRES_DDL)
        self.assertEqual(errs, [])

    def test_mirror_cannot_drift(self):
        pg = parse_ddl(POSTGRES_DDL)
        lite = parse_ddl(SQLITE_SCHEMA)
        # Full table parity: the mirror must cover every canonical table with
        # identical column lists (order included).
        self.assertEqual(set(lite), set(pg))
        for table, cols in lite.items():
            self.assertEqual(cols, pg[table],
                             f"mirror table {table} drifted from canonical DDL")
        # Index parity: every mirror index exists in the canonical DDL; only
        # the two PostgreSQL-only GIN indexes are exempt (SQLite has no GIN).
        pg_idx = set(re.findall(r"CREATE (?:UNIQUE )?INDEX (\w+)", POSTGRES_DDL))
        lite_idx = set(re.findall(r"CREATE (?:UNIQUE )?INDEX (\w+)", SQLITE_SCHEMA))
        self.assertTrue(lite_idx <= pg_idx)
        self.assertEqual(pg_idx - lite_idx, {"posts_tags_gin", "posts_fts_gin"})

    def test_expected_tables(self):
        self.assertEqual(set(parse_ddl(POSTGRES_DDL)),
                         {"users", "soups", "memberships", "follows", "posts",
                          "assets", "imports", "invite_codes",
                          "email_addresses", "reports"})

    def test_slug_and_interval_constraints_pinned(self):
        # Doc 4.1 promises slug length 1-35; doc 15.2 promises patron import
        # intervals down to 15 min (free floor stays 60 by app policy). Both
        # are schema constraints and must survive in DDL and mirror.
        for ddl in (POSTGRES_DDL, SQLITE_SCHEMA):
            self.assertIn("BETWEEN 1 AND 35", ddl)
            self.assertIn("interval_min >= 15", ddl)
        self.assertIn("soups_slug_length", POSTGRES_DDL)


class SQLiteIntegrationTests(unittest.TestCase):
    """The real feed SQL and repost-chain CTE, run against the mirror schema."""

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.executescript(SQLITE_SCHEMA)
        self.db.execute("INSERT INTO users (id, email, password_hash) VALUES (1,'a@x','h')")
        self.db.execute("INSERT INTO users (id, email, password_hash) VALUES (2,'b@x','h')")
        self.db.execute("INSERT INTO soups (id, owner_user_id, slug) VALUES (10, 1, 'alice')")
        self.db.execute("INSERT INTO soups (id, owner_user_id, slug) VALUES (11, 1, 'alice-group')")
        self.db.execute("INSERT INTO soups (id, owner_user_id, slug) VALUES (12, 2, 'bob')")

    def _post(self, soup, us, type_="regular", origin=None, via=None, reacts=None, pid=None):
        # us: integer microseconds; stored as fixed-width ISO-8601 UTC text so
        # that lexicographic order == chronological order (keyset-safe).
        ts = datetime.fromtimestamp(us / 1e6, tz=timezone.utc).isoformat()
        self.db.execute(
            "INSERT INTO posts (id, soup_id, type, body, created_at, origin_id, reposted_via_id, reacts_to_post_id)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (pid, soup, type_, "{}", ts, origin, via, reacts))

    def test_feed_keyset_no_dup_no_gap(self):
        base = 1_700_000_000_000_000
        for i in range(300):
            self._post(10, base + i * 1000, pid=i + 1)
        seen, cursor = [], None
        while True:
            if cursor is None:
                rows = self.db.execute(
                    "SELECT id FROM posts WHERE soup_id=10 ORDER BY created_at DESC, id DESC LIMIT 20").fetchall()
            else:
                rows = self.db.execute(
                    "SELECT id FROM posts WHERE soup_id=10 AND (created_at, id) < (?, ?)"
                    " ORDER BY created_at DESC, id DESC LIMIT 20", cursor).fetchall()
            if not rows:
                break
            seen.extend(r[0] for r in rows)
            last = rows[-1]
            cursor = (self.db.execute("SELECT created_at FROM posts WHERE id=?", (last[0],)).fetchone()[0], last[0])
        self.assertEqual(seen, list(range(300, 0, -1)))

    def test_repost_chain_cte(self):
        # parkaboy(1) -> kundel(2) -> ikari(3), matching the real fixture
        self._post(10, 1000, "image", pid=1)
        self._post(12, 2000, "image", origin=1, via=1, pid=2)
        self._post(10, 3000, "image", origin=1, via=2, pid=3)
        chain = self.db.execute(
            """
            WITH RECURSIVE walk AS (
                SELECT id, reposted_via_id, origin_id, 0 AS depth
                FROM posts WHERE id = 3
                UNION ALL
                SELECT p.id, p.reposted_via_id, p.origin_id, w.depth + 1
                FROM posts p JOIN walk w ON p.id = w.reposted_via_id
            )
            SELECT id, depth FROM walk ORDER BY depth
            """).fetchall()
        self.assertEqual([r[0] for r in chain], [3, 2, 1])
        # denormalized origin_id must equal the walked origin (integrity invariant)
        origin = self.db.execute("SELECT origin_id FROM posts WHERE id=3").fetchone()[0]
        self.assertEqual(origin, chain[-1][0])

    def test_reaction_integrity(self):
        self._post(10, 1000, "image", pid=1)
        self._post(12, 2000, "regular", reacts=1, pid=2)
        n = self.db.execute("SELECT COUNT(*) FROM posts WHERE reacts_to_post_id=1").fetchone()[0]
        self.assertEqual(n, 1)


class AuditHardeningTests(unittest.TestCase):
    """Tests added by the v1.0 audit: coverage holes and mutation survivors.

    Each test closes a specific finding: M2 (upload boundary), M9 (required
    indexes), M10 (exact cost pinning), plus uncovered error branches and
    smoke tests for the report/bench CLI modes.
    """

    def test_unknown_post_type_rejected(self):
        errs = validate_post("bogus", {"x": 1})
        self.assertEqual(len(errs), 1)
        self.assertIn("unknown post type", errs[0])

    def test_upload_boundary_exact_limit_accepted(self):
        # M2 survivor: exactly 10 MiB must be accepted (only > limit rejects)
        d = classify_email(InboundEmail("pic", "", [Attachment("a.png", "image/png", UPLOAD_LIMIT_BYTES)]))
        self.assertIsNone(d.error)
        self.assertEqual(len(d.posts), 1)

    def test_mixed_attachments(self):
        d = classify_email(InboundEmail("mixed", "", [
            Attachment("a.png", "image/png", 100),
            Attachment("b.pdf", "application/pdf", 200)]))
        self.assertEqual([p["type"] for p in d.posts], ["image", "file"])
        self.assertTrue(any("mixed attachments" in n for n in d.notes))

    def test_multiple_bare_links(self):
        d = classify_email(InboundEmail("links", "http://a.example\nhttp://b.example"))
        p = d.posts[0]
        self.assertEqual(p["type"], "link")
        self.assertEqual(p["body"]["url"], "http://a.example")
        self.assertIn("http://b.example", p["body"]["description"])
        self.assertTrue(any("further bare link" in n for n in d.notes))

    def test_unknown_privacy_raises(self):
        with self.assertRaises(ValueError):
            can_view_post("hidden", "everyone", 1, Viewer(2), False)

    def test_dom_window_rejects_negative_page(self):
        with self.assertRaises(ValueError):
            dom_window(-1, 10, 3, 100)

    def test_required_indexes_present(self):
        # M9 survivor: deleting a required index from the DDL must fail CI
        for required in ("posts_soup_keyset", "posts_origin", "posts_reposted_via",
                         "posts_reacts_to", "posts_follow_feed", "posts_tags_gin",
                         "posts_fts_gin", "follows_soup", "reports_unresolved"):
            self.assertIn(f"INDEX {required}", POSTGRES_DDL)

    def test_validate_ddl_catches_broken_fk(self):
        broken = POSTGRES_DDL.replace(
            "REFERENCES users (id)", "REFERENCES nonexistent (id)", 1)
        errs = validate_ddl(broken)
        self.assertTrue(any("missing table nonexistent" in e for e in errs))
        # Column-level FK break (audit S8 / mutant M13): the first
        # "REFERENCES users (id)" in the DDL is constraint-style, so a
        # separate column-level break is required to pin the colref validator.
        broken_colref = POSTGRES_DDL.replace(
            "owner_user_id    BIGINT NOT NULL REFERENCES users (id)",
            "owner_user_id    BIGINT NOT NULL REFERENCES users (nonexistent)", 1)
        errs = validate_ddl(broken_colref)
        self.assertTrue(any("has no such column" in e for e in errs),
                        f"column-level FK break undetected: {errs}")

    def test_validate_ddl_catches_broken_index(self):
        broken = POSTGRES_DDL.replace(
            "CREATE INDEX posts_origin ON posts (origin_id)",
            "CREATE INDEX posts_origin ON posts (nonexistent_col)", 1)
        errs = validate_ddl(broken)
        self.assertTrue(any("posts.nonexistent_col" in e for e in errs))

    def test_validate_ddl_catches_fk_column_and_index_table_errors(self):
        broken = POSTGRES_DDL.replace(
            "REFERENCES users (id)", "REFERENCES users (nonexistent)", 1)
        errs = validate_ddl(broken)
        self.assertTrue(any("has no such column" in e for e in errs),
                        f"expected FK target-column error, got {errs}")
        broken2 = POSTGRES_DDL.replace(
            "CREATE INDEX follows_soup ON follows (soup_id)",
            "CREATE INDEX follows_soup ON missingtable (soup_id)", 1)
        errs2 = validate_ddl(broken2)
        self.assertTrue(any("missing table" in e for e in errs2))

    def test_first_src_accepts_string_lists(self):
        # downsouper variants may emit plain string lists instead of dicts
        posts = import_downsouper({"c": {"posts": [
            {"kind": "video", "id": "p", "timestamp": "Jun 20 2018 12:48:37 UTC",
             "source": [], "content": {"video": ["http://v/x.mp4"]}}]}})
        self.assertEqual(posts[0]["body"]["url"], "http://v/x.mp4")
        self.assertEqual(validate_post("video", posts[0]["body"]), [])

    def test_validate_ddl_catches_owner_column_and_missing_table(self):
        # v1.2: the last uncovered validator error branches (audit S6 class).
        # 1. constraint-style FK whose owner column does not exist
        broken = POSTGRES_DDL.replace("FOREIGN KEY (invited_by)", "FOREIGN KEY (invited_byX)", 1)
        errs = validate_ddl(broken)
        self.assertTrue(any("FK on users.invited_byX" in e for e in errs), errs)
        # 2. column-level FK pointing at a missing table
        broken = POSTGRES_DDL.replace(
            "owner_user_id    BIGINT NOT NULL REFERENCES users (id)",
            "owner_user_id    BIGINT NOT NULL REFERENCES nonexistent (id)", 1)
        errs = validate_ddl(broken)
        self.assertTrue(any("missing table nonexistent" in e for e in errs), errs)
        # 3. column-level regex can also match constraint-style lines whose
        #    first token is not a column name (defensive branch)
        synthetic = ("CREATE TABLE a (\n    id INTEGER PRIMARY KEY,\n"
                     "    FOREIGN KEY (id) REFERENCES b (id)\n);\n"
                     "CREATE TABLE b (\n    id INTEGER PRIMARY KEY\n);")
        errs = validate_ddl(synthetic)
        self.assertTrue(any("FK on a.FOREIGN" in e for e in errs), errs)
        self.assertEqual(validate_ddl(synthetic.replace(
            "FOREIGN KEY (id) REFERENCES b (id)",
            "extra INTEGER REFERENCES b (id)")), [])

    def test_import_ignores_non_dict_chunks(self):
        # downsouper dumps may contain non-dict chunk entries; they are
        # skipped, never crash the import (both strict and report mode).
        doc = {"junk-str": "not a chunk", "junk-list": [1, 2],
               "ok": {"posts": [{"kind": "regular", "id": "p1",
                                "timestamp": "Jun 20 2018 12:48:37 UTC",
                                "source": [], "content": {"body": "hi"}}]}}
        posts = import_downsouper(doc)
        self.assertEqual(len(posts), 1)
        rep = import_downsouper_report(doc)
        self.assertEqual(len(rep["posts"]), 1)
        self.assertEqual(rep["skipped"], [])

    def test_apply_mutant_refuses_ambiguous_or_missing_anchor(self):
        # The mutation gate must fail loudly, not silently no-op, when a
        # mutant anchor rots (appears twice or not at all).
        source = open(__file__, encoding="utf-8").read()
        for bad_old in ("", "def ", "self.assertEqual"):
            mutant = {"id": "MX", "name": "broken", "old": bad_old, "new": "x"}
            with self.assertRaises(ValueError):
                apply_mutant(source, mutant)

    def test_costs_pinned_exact(self):
        # M10 survivor: the model is deterministic, so pin exact values.
        # v1.2 re-pin: the second-jurisdiction backup (doc 10.1) is priced
        # as a second Storage Box of the same tier (doc Appendix H, H2).
        year1 = monthly_cost(10_000, 150_000, 12, split_app_db=False)
        peak = monthly_cost(70_000, 1_000_000, 15, split_app_db=True)
        stress = monthly_cost(250_000, 2_500_000, 15, split_app_db=True)
        self.assertEqual(year1["total_eur"], 32.28)
        self.assertEqual(peak["total_eur"], 185.60)
        self.assertEqual(stress["total_eur"], 557.81)
        self.assertEqual(peak["storage_box_tier"], "BX31/10TB")
        self.assertEqual(stress["storage_box_tier"], "2x BX41/20TB")
        for c in (year1, peak, stress):
            self.assertEqual(c["second_provider_box_eur"], c["storage_box_eur"])
        self.assertEqual((year1["eur_per_user_month"], year1["vs_soup_2020_pct"]),
                         (0.0032, 0.3))
        self.assertEqual((peak["eur_per_user_month"], peak["vs_soup_2020_pct"]),
                         (0.0027, 1.9))
        self.assertEqual((stress["eur_per_user_month"], stress["vs_soup_2020_pct"]),
                         (0.0022, 5.6))

    def test_second_backup_priced(self):
        # Doc 10.1 makes the second-jurisdiction copy non-negotiable; the
        # cost model must never silently drop it again.
        for n, visits, pv, split in ((10_000, 150_000, 12, False),
                                     (70_000, 1_000_000, 15, True),
                                     (250_000, 2_500_000, 15, True)):
            c = monthly_cost(n, visits, pv, split)
            self.assertGreater(c["second_provider_box_eur"], 0.0)
            components = (c["app_vm_eur"] + c["db_vm_eur"] + c["hetzner_backups_eur"]
                          + c["r2_storage_eur"] + c["r2_reads_eur"] + c["r2_writes_eur"]
                          + c["storage_box_eur"] + c["second_provider_box_eur"]
                          + c["domain_eur"])
            self.assertAlmostEqual(components, c["total_eur"], places=1)

    def test_report_smoke(self):
        r = report()
        for header in ("Traffic / capacity", "Storage (lognormal", "Monthly cost",
                       "Export", "32.28", "185.60", "557.81",
                       "backups", "second-provider", "domain"):
            self.assertIn(header, r)

    def test_mutant_definitions(self):
        # The mutation gate (doc 13.1/13.4) is only real if every mutant
        # anchors uniquely to this source; otherwise it silently rots.
        # Skipped inside gate runs: the anchor is mutated there by design, and
        # a self-referential kill must not mask weak domain coverage.
        if os.environ.get("SOUP_PP_MUTANT_RUN"):
            self.skipTest("anchor self-check skipped inside mutation gate run")
        with open(__file__, encoding="utf-8") as fh:
            source = fh.read()
        code = _mutant_target_source(source)
        self.assertEqual(len(MUTANTS), 13)
        ids = [m["id"] for m in MUTANTS]
        self.assertEqual(len(set(ids)), 13)
        for m in MUTANTS:
            self.assertNotEqual(m["old"], m["new"])
            self.assertEqual(code.count(m["old"]), 1,
                             f"{m['id']} anchor not unique")
            mutated = apply_mutant(source, m)
            self.assertNotEqual(mutated, source, m["id"])
            self.assertIn(m["new"], _mutant_target_source(mutated), m["id"])

    def test_bench_smoke(self):
        b = bench(n=20_000, chain_depth=5)
        self.assertIn("deep pagination", b)
        self.assertIn("endless-scroll DOM nodes", b)
        self.assertIn("repost-chain CTE, depth 5", b)
        self.assertIn("645,030 DOM nodes", b)
        self.assertIn("1,800 DOM nodes", b)

    def test_cursor_roundtrip_property(self):
        rng = random.Random(1234)
        for _ in range(100):
            us, pid = rng.randrange(10**15), rng.randrange(10**9)
            self.assertEqual(decode_cursor(encode_cursor(us, pid)), (us, pid))

    def test_keyset_walk_property(self):
        rng = random.Random(99)
        for n, limit in ((1, 1), (37, 5), (200, 13), (1000, 20)):
            items = [(rng.randrange(10**12), i, i) for i in range(n)]
            cursor, seen = None, []
            while True:
                page, cursor = keyset_page(items, cursor, limit)
                seen.extend(t[2] for t in page)
                if cursor is None:
                    break
            expected = [t[2] for t in sorted(items, key=lambda t: (t[0], t[1]), reverse=True)]
            self.assertEqual(seen, expected)

    def test_windowing_invariants_property(self):
        rng = random.Random(7)
        for _ in range(50):
            total = rng.randrange(1, 5000)
            page_size = rng.randrange(1, 50)
            keep = rng.randrange(1, 6)
            last_page = (total + page_size - 1) // page_size - 1
            for idx in {0, last_page // 2, last_page}:
                w = dom_window(idx, page_size, keep, total)
                self.assertLessEqual(len(w), keep * page_size)
                self.assertIn(min(idx * page_size, total - 1) if total else -1,
                              w + [-1])
                self.assertLessEqual(max(w), total)

    def test_tag_roundtrip_property(self):
        rng = random.Random(21)
        words = ["a", "b", "c", "nsfw", "xkcd", "gif"]
        for _ in range(100):
            tags = rng.sample(words, rng.randrange(1, 5))
            self.assertEqual(parse_tags(", ".join(tags)), tags)


class ReportDataTests(unittest.TestCase):
    """The structured model output is the single source for report(),
    --json, and the document audit harness. It must stay pinned to the
    underlying model functions and to the exact figures the doc publishes
    (doc Appendix A is verbatim report() output)."""

    def test_cost_rows_match_monthly_cost(self):
        rows = {r["key"]: r for r in report_data()["cost"]}
        for s in [s for s in SCENARIOS if not s.traffic_only]:
            row = rows[s.key]
            c = monthly_cost(s.users, s.visits_per_month, s.pv_per_visit, s.split_app_db)
            self.assertEqual(row["total_eur"], c["total_eur"], s.key)
            self.assertEqual(row["r2_total_eur"], round(
                c["r2_storage_eur"] + c["r2_reads_eur"] + c["r2_writes_eur"], 2))

    def test_scenarios_pinned(self):
        self.assertEqual([s.key for s in SCENARIOS],
                         ["year-1", "soup-peak", "soup-peak-10x", "stress-250k"])
        data = report_data()
        self.assertEqual({r["key"] for r in data["traffic"]},
                         {"year-1", "soup-peak", "soup-peak-10x"})
        self.assertEqual([r["key"] for r in data["storage"]],
                         ["year-1", "soup-peak", "stress-250k"])
        totals = {r["key"]: r["total_eur"] for r in data["cost"]}
        self.assertEqual(totals, {"year-1": 32.28, "soup-peak": 185.60,
                                  "stress-250k": 557.81})
        users = {r["key"]: r["users"] for r in data["storage"]}
        self.assertEqual(users, {"year-1": 10_000, "soup-peak": 70_000,
                                 "stress-250k": 250_000})

    def test_ten_x_traffic_row_is_peak_scaled(self):
        rows = {r["key"]: r for r in report_data()["traffic"]}
        self.assertLess(abs(rows["soup-peak-10x"]["avg_rps"]
                            - 10 * rows["soup-peak"]["avg_rps"]), 0.1)
        self.assertLess(abs(rows["soup-peak-10x"]["peak_rps"]
                            - 10 * rows["soup-peak"]["peak_rps"]), 0.1)

    def test_report_renders_every_scenario_figure(self):
        r = report()
        for row in report_data()["cost"]:
            self.assertIn(f"{row['total_eur']:.2f}", r)
        for row in report_data()["storage"]:
            self.assertIn(str(row["total_posts"]), r)
        self.assertIn("7.60 GiB", r)

    def test_json_mode_roundtrip(self):
        import subprocess
        proc = subprocess.run([sys.executable, os.path.abspath(__file__), "--json"],
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr[-300:])
        self.assertEqual(json.loads(proc.stdout), report_data())


class DownsouperImportTests(unittest.TestCase):
    def test_real_fixtures(self):
        posts = import_downsouper(DOWNSOUPER_FIXTURE)
        self.assertEqual(len(posts), 3)

        img = posts[0]
        self.assertEqual(img["type"], "image")
        self.assertTrue(img["is_repost"])
        self.assertEqual(img["origin_author"], "parkaboy")
        self.assertEqual(img["direct_author"], "kundel")
        self.assertEqual(img["body"]["url"], "https://asset.soup.io/asset/14385/6111_ca55.jpeg")

        quote = posts[1]
        self.assertEqual(quote["type"], "quote")
        self.assertIn("Kafka", quote["body"]["source"])

        reaction = posts[2]
        self.assertTrue(reaction["is_reaction"])
        self.assertFalse(reaction["is_repost"])
        self.assertEqual(reaction["type"], "regular")

    def test_all_kinds_satisfy_contracts(self):
        # Audit finding S1: the importer once emitted contract-violating bodies
        # for link/video/audio (field 'body' not allowed, url set to a dict).
        # Every mapped kind must now produce a validate_post-clean body.
        # v1.2: extended from 6 to all 9 kinds (doc 4.11 claims "every mapped
        # kind, image through event"; image/quote/regular were only covered
        # by the fixture test, which does not validate contracts).
        fixtures = {
            "regular": {"kind": "regular", "id": "p0", "timestamp": "Jun 20 2018 12:48:37 UTC",
                        "source": [], "content": {"body": "just text"}},
            "image": {"kind": "image", "id": "p0b", "timestamp": "Jun 20 2018 12:48:37 UTC",
                      "source": [], "content": {"body": "a pic",
                                                "images": [{"src": "http://i/x.png"}]}},
            "quote": {"kind": "quote", "id": "p0c", "timestamp": "Jun 20 2018 12:48:37 UTC",
                      "source": [], "content": {"body": "a quote", "cite": "someone"}},
            "link":  {"kind": "link", "id": "p1", "timestamp": "Jun 20 2018 12:48:37 UTC",
                      "source": [], "content": {"body": "a link", "url": "http://example.com"}},
            "video": {"kind": "video", "id": "p2", "timestamp": "Jun 20 2018 12:48:37 UTC",
                      "source": [], "content": {"body": "vid", "video": [{"src": "http://v/x.mp4"}]}},
            "audio": {"kind": "audio", "id": "p3", "timestamp": "Jun 20 2018 12:48:37 UTC",
                      "source": [], "content": {"body": "song", "audio": [{"src": "http://a/x.mp3"}]}},
            "file":  {"kind": "file", "id": "p4", "timestamp": "Jun 20 2018 12:48:37 UTC",
                      "source": [], "content": {"body": "doc", "file": [{"src": "http://f/x.pdf"}]}},
            "review": {"kind": "review", "id": "p5", "timestamp": "Jun 20 2018 12:48:37 UTC",
                       "source": [], "content": {"body": "great stuff"}},
            "event": {"kind": "event", "id": "p6", "timestamp": "Jun 20 2018 12:48:37 UTC",
                      "source": [], "content": {"body": "come by", "title": "meetup"}},
        }
        self.assertEqual(set(fixtures), set(POST_TYPES))
        for name, fx in fixtures.items():
            posts = import_downsouper({"c": {"posts": [fx]}})
            self.assertEqual(posts[0]["type"], name)
            errs = validate_post(posts[0]["type"], posts[0]["body"])
            self.assertEqual(errs, [], f"{name}: {errs}")

    def test_missing_media_refused(self):
        # v1.2 finding: media kinds without a media source used to emit
        # contract-invalid bodies (url/file = None) instead of being refused.
        for kind, content in (
            ("image", {"body": "no media"}),
            ("video", {"body": "no media"}),
            ("audio", {"body": "no media"}),
            ("file", {"body": "no media"}),
        ):
            bad = {"c": {"posts": [{"kind": kind, "id": "x",
                                   "timestamp": "Jun 20 2018 12:48:37 UTC",
                                   "source": [], "content": content}]}}
            with self.assertRaises(ValueError, msg=kind):
                import_downsouper(bad)

    def test_import_report_mode(self):
        # Doc 14.3: the import pipeline produces a report (counts by type,
        # skipped items with reasons) that the user must acknowledge; the
        # importer refuses unmappable posts but never silently drops them.
        doc = {"c": {"posts": [
            {"kind": "regular", "id": "ok1", "timestamp": "Jun 20 2018 12:48:37 UTC",
             "source": [], "content": {"body": "fine"}},
            {"kind": "unknown", "id": "bad1", "content": {}},
            {"kind": "image", "id": "bad2", "timestamp": "Jun 20 2018 12:48:37 UTC",
             "source": [], "content": {"body": "no image"}},
            {"kind": "quote", "id": "ok2", "timestamp": "Jun 20 2018 12:48:37 UTC",
             "source": [], "content": {"body": "q", "cite": "c"}},
        ]}}
        rep = import_downsouper_report(doc)
        self.assertEqual(rep["counts_by_type"], {"regular": 1, "quote": 1})
        self.assertEqual(len(rep["posts"]), 2)
        self.assertEqual([s["external_id"] for s in rep["skipped"]], ["bad1", "bad2"])
        self.assertIn("unmappable post kind", rep["skipped"][0]["reason"])
        self.assertIn("no image source", rep["skipped"][1]["reason"])
        for post in rep["posts"]:
            self.assertEqual(validate_post(post["type"], post["body"]), [])

    def test_reaction_target_preserved(self):
        # v1.2 finding: the importer dropped the reaction target even though
        # doc 14.3 promises reaction reconstruction. The real fixture's
        # reaction points at my-great-inspirations' post.
        posts = import_downsouper(DOWNSOUPER_FIXTURE)
        reaction = [p for p in posts if p["is_reaction"]][0]
        self.assertEqual(reaction["reacts_to_permalink"],
                         "https://my-great-inspirations.soup.io/post/676707442/Image")
        for p in posts:
            if not p["is_reaction"]:
                self.assertIsNone(p["reacts_to_permalink"])

    def test_refuses_unknown_kind(self):
        bad = {"c": {"posts": [{"kind": "unknown", "id": "x", "content": {}}]}}
        with self.assertRaises(ValueError):
            import_downsouper(bad)

    def test_timestamp_parseable(self):
        for p in import_downsouper(DOWNSOUPER_FIXTURE):
            datetime.strptime(p["created_at"], "%b %d %Y %H:%M:%S %Z")


# ---------------------------------------------------------------------------
# Report mode: computed model tables for the design document
# ---------------------------------------------------------------------------

def bench(n: int = 200_000, chain_depth: int = 20) -> str:
    """Benchmarks backing the design decisions (see design doc appendix B).

    `n` is the pagination table size; reduced in the smoke test. Timings are
    machine-dependent (the doc pins one reference run); the structural claims
    (keyset O(1) in depth, DOM window size) are invariant and test-asserted.
    """
    from datetime import datetime as _dt
    db = sqlite3.connect(":memory:")
    db.executescript(SQLITE_SCHEMA)
    db.execute("INSERT INTO soups (id, owner_user_id, slug) VALUES (1, 1, 'bench')")
    page = 20
    base = 1_600_000_000_000_000
    db.executemany(
        "INSERT INTO posts (id, soup_id, type, body, created_at) VALUES (?,?, 'regular','{}',?)",
        ((i + 1, 1, _dt.fromtimestamp((base + i * 1000) / 1e6, tz=timezone.utc).isoformat())
         for i in range(n)))
    db.commit()

    def best_of(fn, reps=15):
        fn()
        ts = []
        for _ in range(reps):
            s = time.perf_counter()
            rows = fn()
            ts.append(time.perf_counter() - s)
        return min(ts) * 1000, len(rows)

    lines = [f"-- deep pagination, page size 20, {n} rows (SQLite stand-in) --"]
    lines.append(f"{'depth':>8} {'OFFSET ms':>10} {'keyset ms':>10}")
    depths = (0, n // 200, n // 40, n // 20 - n // 2000)
    for depth in depths:
        off_ms, n1 = best_of(lambda d=depth: db.execute(
            "SELECT id FROM posts WHERE soup_id=1 ORDER BY created_at DESC, id DESC"
            " LIMIT 20 OFFSET ?", (d * page,)).fetchall())
        row = db.execute("SELECT created_at, id FROM posts WHERE soup_id=1"
                         " ORDER BY created_at DESC, id DESC LIMIT 1 OFFSET ?",
                         (depth * page,)).fetchone()
        key_ms, n2 = best_of(lambda c=row: db.execute(
            "SELECT id FROM posts WHERE soup_id=1 AND (created_at, id) < (?, ?)"
            " ORDER BY created_at DESC, id DESC LIMIT 20", c).fetchall())
        assert n1 == n2 == page
        lines.append(f"{depth:>8} {off_ms:>10.3f} {key_ms:>10.3f}")

    lines.append("\n-- endless-scroll DOM nodes (heavy user 21,501 posts, ~30 nodes/post) --")
    posts = 21_501
    no_window = posts * 30
    w = dom_window(posts // page - 1, page, 3, posts)
    lines.append(f"without windowing, full scroll: {no_window:,} DOM nodes")
    lines.append(f"with keep_pages=3, page_size=20: {len(w) * 30:,} DOM nodes "
                 f"({100 * len(w) * 30 / no_window:.2f}%)")

    # Repost-chain CTE cost at the design's worst case (doc section 7.2)
    db.execute("INSERT INTO soups (id, owner_user_id, slug) VALUES (2, 1, 'chain')")
    prev, origin = None, None
    for i in range(chain_depth + 1):
        ts = _dt.fromtimestamp((base + 1_000_000 + i * 1000) / 1e6, tz=timezone.utc).isoformat()
        cur = db.execute(
            "INSERT INTO posts (soup_id, type, body, created_at, origin_id, reposted_via_id)"
            " VALUES (2,'regular','{}',?,1,?)", (ts, prev)).lastrowid
        if prev is None:
            db.execute("UPDATE posts SET origin_id=NULL, reposted_via_id=NULL WHERE id=?", (cur,))
            origin = cur
        else:
            db.execute("UPDATE posts SET origin_id=? WHERE id=?", (origin, cur))
        prev = cur
    walk_sql = """
    WITH RECURSIVE walk AS (
        SELECT id, reposted_via_id, 0 AS depth FROM posts WHERE id = ?
        UNION ALL
        SELECT p.id, p.reposted_via_id, w.depth+1 FROM posts p JOIN walk w ON p.id = w.reposted_via_id
    )
    SELECT id, depth FROM walk ORDER BY depth
    """
    ms, _ = best_of(lambda: db.execute(walk_sql, (prev,)).fetchall(), reps=30)
    rows = db.execute(walk_sql, (prev,)).fetchall()
    assert len(rows) == chain_depth + 1
    lines.append(f"\n-- repost-chain CTE, depth {chain_depth} --")
    lines.append(f"chain walk: {ms:.3f} ms, {len(rows)} posts traversed")
    return "\n".join(lines)


@dataclass(frozen=True)
class Scenario:
    """One loaded/priced scenario of the capacity and cost model.

    The single source of truth for the traffic, storage, and cost tables:
    `report_data()`, `report()`, the `--json` mode, and the document audit
    harness all consume SCENARIOS, never re-declared literals. A scenario
    that exists here but not in the document (or vice versa) must be a
    reviewed decision, not an unnoticed drift; this is the failure class
    the v1.0/v1.2 audits kept catching (doc Appendix G D3, Appendix H H8).
    """

    key: str
    label: str
    cost_label: str
    users: int
    visits_per_month: int
    pv_per_visit: float
    workers: int
    split_app_db: bool
    traffic_only: bool = False
    cost_only: bool = False


SCENARIOS: list[Scenario] = [
    Scenario("year-1", "year-1 (10k users)", "year-1",
             10_000, 150_000, 12, 4, split_app_db=False),
    Scenario("soup-peak", "soup-peak (70k active)", "soup-peak",
             70_000, 1_000_000, 15, 16, split_app_db=True),
    Scenario("soup-peak-10x", "10x soup-peak", "",
             70_000, 10_000_000, 15, 16, split_app_db=True, traffic_only=True),
    Scenario("stress-250k", "stress 250k", "stress 250k",
             250_000, 2_500_000, 15, 16, split_app_db=True, cost_only=True),
]


def report_data() -> dict:
    """Structured model tables (deterministic, seed=42).

    `report()` renders this for humans, `--json` emits it for tooling, and
    the document audit harness recomputes every headline figure from it.
    Consumers must use this structure, not parse the formatted strings.
    """
    data: dict[str, list] = {"traffic": [], "storage": [], "cost": [], "export": []}
    for s in [s for s in SCENARIOS if not s.cost_only]:
        m = traffic_model(s.visits_per_month, s.pv_per_visit, peak_factor=10,
                          workers=s.workers, render_seconds=0.05)
        data["traffic"].append({"key": s.key, "label": s.label, **m})
    for s in [s for s in SCENARIOS if not s.traffic_only]:
        data["storage"].append({"key": s.key, **storage_model(s.users)})
    for s in [s for s in SCENARIOS if not s.traffic_only]:
        c = monthly_cost(s.users, s.visits_per_month, s.pv_per_visit, s.split_app_db)
        r2_total = round(c["r2_storage_eur"] + c["r2_reads_eur"] + c["r2_writes_eur"], 2)
        data["cost"].append({"key": s.key, "label": s.cost_label,
                            "r2_total_eur": r2_total, **c})
    e = export_estimate(21_501)
    data["export"].append({"key": "heavy-user", "label": "heavy user (21.5k)", **e})
    return data


def report() -> str:
    d = report_data()
    lines = []
    lines.append("== soup++ computed model tables (deterministic, seed=42) ==")
    lines.append("\n-- Traffic / capacity --")
    for row in d["traffic"]:
        lines.append(f"{row['label']:28s} avg {row['avg_rps']:>6} rps, peak {row['peak_rps']:>6} rps, "
                     f"capacity {row['capacity_rps']:>5} rps, headroom x{row['headroom']}")
    lines.append("\n-- Storage (lognormal, median 80 posts, sigma 1.5, cap 50k) --")
    for row in d["storage"]:
        lines.append(f"{row['users']:>7d} users: {row['total_posts']:>10d} posts, p99 {row['p99_posts']:>6d}, "
                     f"media {row['media_gb']:>9.1f} GiB, db {row['db_gb']:>7.1f} GiB")
    lines.append("\n-- Monthly cost (EUR excl. VAT, Dec 2026 prices) --")
    for row in d["cost"]:
        lines.append(f"{row['label']:12s} total EUR {row['total_eur']:>7.2f} "
                     f"(app {row['app_vm_eur']}, db {row['db_vm_eur']}, backups {row['hetzner_backups_eur']}, "
                     f"r2 {row['r2_total_eur']:.2f}, box {row['storage_box_eur']} [{row['storage_box_tier']}] "
                     f"+ {row['second_provider_box_eur']} second-provider, domain {row['domain_eur']}, "
                     f"EUR/user {row['eur_per_user_month']}, {row['vs_soup_2020_pct']}% of soup 2020)")
    lines.append("\n-- Export --")
    for row in d["export"]:
        lines.append(f"{row['label']:28s} {row['total_gb']:.2f} GiB, {row['minutes_at_throughput']} min at 50 MB/s")
    return "\n".join(lines)


def main() -> int:
    if "--report" in sys.argv:
        print(report())
        return 0
    if "--json" in sys.argv:
        print(json.dumps(report_data(), indent=2))
        return 0
    if "--bench" in sys.argv:
        print(bench())
        return 0
    if "--mutants" in sys.argv:
        print(run_mutants())
        return 0
    unittest.main(verbosity=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())