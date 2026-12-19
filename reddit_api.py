# -*- coding: utf-8 -*-
"""Reddit API path — auto-fetch Hajj/Umrah posts + URL import.

    Reddit API  ->  reddit_api.py  ->  ai_pipeline.py   (via app._analyze_and_store_items)

THIN wrapper over external_sources.search_reddit_posts() (same
REDDIT_CLIENT_ID / REDDIT_CLIENT_SECRET / REDDIT_USER_AGENT, same item
shape). It adds:

    source_type = "Reddit_API"
    source_url  = <post url>

and fetch_from_url() for the bulk importer (post / subreddit / user links).
Never returns fake data; raises RedditFetchError with a bilingual reason.
"""
import os
import re
from datetime import datetime, timezone

import requests

import external_sources

RedditFetchError = external_sources.RedditFetchError

SOURCE = "reddit"
SOURCE_TYPE = "Reddit_API"
_TIMEOUT = getattr(external_sources, "TIMEOUT", 15)


def configured() -> bool:
    return bool(os.environ.get("REDDIT_CLIENT_ID") and os.environ.get("REDDIT_CLIENT_SECRET"))


def fetch(max_posts: int = 20, max_comments_per_post: int = 8) -> dict:
    """Search Reddit for Hajj/Umrah posts (+ top comments) ready for the pipeline."""
    result = external_sources.search_reddit_posts(
        max_posts=max_posts, max_comments_per_post=max_comments_per_post)
    items = result.get("items") or []
    for it in items:
        it["source_type"] = SOURCE_TYPE
        it["source_url"] = it.get("url")
    return {"query": result.get("query"), "items": items}


# ------------------------------------------------------------------ #
# URL import:  post link / r/<subreddit> link / u/<user> link
# ------------------------------------------------------------------ #
def _iso(ts):
    return (datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
            if ts else datetime.now(timezone.utc).isoformat())


def _post_item(d):
    text = (d.get("selftext") or d.get("title") or "").strip()
    if not text:
        return None
    permalink = ("https://reddit.com" + d["permalink"]) if d.get("permalink") else None
    return {
        "external_id": "reddit:" + str(d.get("id")),
        "text": text[:2000],
        "author": "u/" + (d.get("author") or "reddit"),
        "created_at": _iso(d.get("created_utc")),
        "likes": int(d.get("ups") or d.get("score") or 0),
        "source": "reddit", "url": permalink, "kind": "post",
        "title": d.get("title"), "community": d.get("subreddit"),
        "source_type": SOURCE_TYPE, "source_url": permalink,
    }


def _comment_item(cd, fallback_url, subreddit):
    ctext = (cd.get("body") or "").strip()
    if not ctext:
        return None
    url = ("https://reddit.com" + cd["permalink"]) if cd.get("permalink") else fallback_url
    return {
        "external_id": "reddit:" + str(cd.get("id") or ""),
        "text": ctext[:2000],
        "author": "u/" + (cd.get("author") or "reddit"),
        "created_at": _iso(cd.get("created_utc")),
        "likes": int(cd.get("ups") or cd.get("score") or 0),
        "source": "reddit", "url": url, "kind": "comment",
        "community": subreddit, "source_type": SOURCE_TYPE, "source_url": url,
    }


def _get(path, params, headers):
    try:
        r = requests.get("https://oauth.reddit.com" + path, params=params,
                         headers=headers, timeout=_TIMEOUT)
    except Exception as e:
        print(f"[reddit_api] network error: {e}")
        raise RedditFetchError("Network error contacting Reddit",
                               "خطأ في الاتصال بخدمة Reddit", 502)
    if r.status_code == 429:
        raise RedditFetchError("Reddit rate limit reached — try again shortly",
                               "تم تجاوز حد طلبات Reddit — حاول بعد قليل", 429)
    if r.status_code == 404:
        raise RedditFetchError("Reddit page not found", "صفحة Reddit غير موجودة", 404)
    if r.status_code != 200:
        print(f"[reddit_api] HTTP {r.status_code}: {r.text[:300]}")
        raise RedditFetchError(f"Reddit API error (HTTP {r.status_code})",
                               f"خطأ من Reddit (HTTP {r.status_code})", 502)
    return r.json()


def fetch_from_url(url: str, limit: int = 150) -> dict:
    """Fetch up to `limit` items from a Reddit post, subreddit or user URL."""
    limit = max(5, min(int(limit or 150), 500))
    access, agent = external_sources._reddit_access_token()
    headers = {"Authorization": f"Bearer {access}", "User-Agent": agent}
    s = (url or "").strip()

    # 1) a single post link -> the post + its top comments
    m = re.search(r"reddit\.com/(?:r/([A-Za-z0-9_]+)/)?comments/([A-Za-z0-9]+)", s, re.I)
    if m:
        pid = m.group(2)
        listing = _get(f"/comments/{pid}", {"limit": limit, "sort": "top"}, headers)
        items, sub = [], m.group(1)
        if isinstance(listing, list) and listing:
            posts = (listing[0].get("data", {}) or {}).get("children", []) or []
            post_url = None
            for p in posts:
                d = p.get("data", {}) or {}
                sub = d.get("subreddit") or sub
                it = _post_item(d)
                if it:
                    post_url = it["url"]
                    items.append(it)
            if len(listing) > 1:
                for c in (listing[1].get("data", {}) or {}).get("children", []) or []:
                    if c.get("kind") != "t1":
                        continue
                    it = _comment_item(c.get("data", {}) or {}, post_url, sub)
                    if it:
                        items.append(it)
        return {"query": f"post:{pid}", "items": items[:limit]}

    # 2) a subreddit link -> its newest posts
    m = re.search(r"reddit\.com/r/([A-Za-z0-9_]+)", s, re.I)
    if m:
        sub = m.group(1)
        data = _get(f"/r/{sub}/new", {"limit": min(limit, 100)}, headers)
        items = [it for it in (_post_item((c.get("data") or {}))
                               for c in (data.get("data", {}) or {}).get("children", []) or []) if it]
        return {"query": f"r/{sub}", "items": items[:limit]}

    # 3) a user link -> their recent posts
    m = re.search(r"reddit\.com/(?:u|user)/([A-Za-z0-9_\-]+)", s, re.I)
    if m:
        user = m.group(1)
        data = _get(f"/user/{user}/submitted", {"limit": min(limit, 100)}, headers)
        items = [it for it in (_post_item((c.get("data") or {}))
                               for c in (data.get("data", {}) or {}).get("children", []) or []) if it]
        return {"query": f"u/{user}", "items": items[:limit]}

    raise RedditFetchError("Could not read a Reddit post, subreddit or user from that link",
                           "تعذّر التعرّف على منشور أو مجتمع أو مستخدم Reddit من الرابط", 400)
