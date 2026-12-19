# -*- coding: utf-8 -*-
"""No-API import for a single X (Twitter) post link.

    X post URL  ->  x_noapi.py  ->  (pipeline: dedup/filter/sentiment/save)

IMPORTANT — what this does and does NOT do:
  * It uses ONLY X's own PUBLIC EMBED endpoints, the same ones X provides for
    embedding tweets on any website:
        - https://cdn.syndication.twimg.com/tweet-result   (embed data JSON)
        - https://publish.twitter.com/oembed               (official oEmbed)
  * It does NOT log in, does NOT solve CAPTCHAs, does NOT scrape the private
    timeline, and does NOT bypass any X protection or rate limit. If X does
    not expose the data through these public embed endpoints, we STOP and
    return a clear "not available without API" message — we never circumvent.

Reality of replies: X's public embed endpoints return the tweet itself and,
for threads, the small amount of conversation context X chooses to expose.
The full list of arbitrary user REPLIES is not available through any permitted
no-API method — fetching those requires the official API. So this module
imports every reply/quote X's embed data legitimately exposes (capped at the
requested limit); if only the post itself is available it imports that and the
caller explains that full replies need the API.
"""
import math
import re

import requests

import external_sources

XFetchError = external_sources.XFetchError
_TIMEOUT = getattr(external_sources, "TIMEOUT", 15)

# A normal browser UA — we are calling PUBLIC embed endpoints exactly as a
# website embedding a tweet would. This is not a protection bypass.
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

_SYND = "https://cdn.syndication.twimg.com/tweet-result"
_OEMBED = "https://publish.twitter.com/oembed"


def _base36(n: float) -> str:
    """Mimic JS Number.prototype.toString(36) for the syndication token."""
    if n == 0:
        return "0"
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    intpart = int(n)
    frac = n - intpart
    out = ""
    if intpart == 0:
        out = "0"
    else:
        i = intpart
        while i:
            out = digits[i % 36] + out
            i //= 36
    if frac > 0:
        out += "."
        for _ in range(24):
            frac *= 36
            d = int(frac)
            out += digits[d]
            frac -= d
            if frac <= 0:
                break
    return out


def _syndication_token(tid: str) -> str:
    """The public token X's embed widget derives from the tweet id:
    ((id / 1e15) * PI).toString(36) with zeros and dots removed."""
    try:
        v = (int(tid) / 1e15) * math.pi
        s = _base36(v)
        return re.sub(r"[0.]+", "", s) or "a"
    except Exception:
        return "a"


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip()


def _extract_from_syndication(data: dict, limit: int):
    """Pull the tweet + any conversation/quote context the embed JSON exposes."""
    items = []

    def add(entry):
        if not entry or len(items) >= limit:
            return
        text = _clean(entry.get("text") or "")
        tid = str(entry.get("id_str") or entry.get("id") or "")
        if not text or not tid:
            return
        user = (entry.get("user") or {})
        handle = user.get("screen_name")
        fav = entry.get("favorite_count") or entry.get("favoriteCount") or 0
        url = (f"https://twitter.com/{handle}/status/{tid}" if handle
               else f"https://twitter.com/i/web/status/{tid}")
        items.append({
            "external_id": "x:" + tid,
            "text": text,
            "author": ("@" + handle) if handle else "X post",
            "created_at": entry.get("created_at") or external_sources.datetime.now(
                external_sources.timezone.utc).isoformat(),
            "likes": int(fav or 0),
            "source": "x",
            "url": url,
            "kind": "post",
            "source_type": "X_NoAPI_Import",
            "source_url": url,
        })

    # the tweet itself
    add(data)
    # a parent tweet (thread context), if present
    if isinstance(data.get("parent"), dict):
        add(data["parent"])
    # quoted tweet, if present
    if isinstance(data.get("quoted_tweet"), dict):
        add(data["quoted_tweet"])
    # any conversation/replies X chose to expose in the embed payload
    for key in ("conversation", "replies", "descendants"):
        seq = data.get(key)
        if isinstance(seq, list):
            for e in seq:
                add(e if isinstance(e, dict) else {})
    return items


def fetch_status(url: str, tweet_id: str, limit: int = 150) -> dict:
    """Best-effort no-API import of a single X post via public embed endpoints.

    Returns {"query", "items", "replies_available": bool, "note_ar", "note_en"}.
    Raises XFetchError (clear bilingual message) only when NOTHING at all can be
    retrieved through the permitted public endpoints — never a silent empty."""
    limit = max(1, min(int(limit or 150), 150))
    headers = {"User-Agent": _UA, "Accept": "application/json"}

    # 1) Official public embed data (tweet + whatever context X exposes)
    data = None
    try:
        params = {"id": tweet_id, "token": _syndication_token(tweet_id), "lang": "en"}
        r = requests.get(_SYND, params=params, headers=headers, timeout=_TIMEOUT)
        print(f"[IMPORT][X-noapi] syndication status: {r.status_code}", flush=True)
        if r.status_code == 200:
            data = r.json()
    except Exception as e:
        print(f"[IMPORT][X-noapi] syndication error: {e}", flush=True)

    items = _extract_from_syndication(data or {}, limit) if data else []

    # 2) Fallback: official oEmbed (returns the tweet's text only, no token)
    if not items:
        try:
            params = {"url": f"https://twitter.com/i/web/status/{tweet_id}",
                      "omit_script": "1", "dnt": "true", "lang": "en"}
            r = requests.get(_OEMBED, params=params, headers=headers, timeout=_TIMEOUT)
            print(f"[IMPORT][X-noapi] oembed status: {r.status_code}", flush=True)
            if r.status_code == 200:
                html = (r.json() or {}).get("html") or ""
                # strip tags -> the tweet text inside the blockquote
                text = _clean(re.sub(r"<[^>]+>", " ", html))
                text = re.sub(r"https?://t\.co/\S+", "", text).strip()
                if text:
                    u = f"https://twitter.com/i/web/status/{tweet_id}"
                    items = [{
                        "external_id": "x:" + tweet_id, "text": text[:2000],
                        "author": "X post", "created_at": external_sources.datetime.now(
                            external_sources.timezone.utc).isoformat(),
                        "likes": 0, "source": "x", "url": u, "kind": "post",
                        "source_type": "X_NoAPI_Import", "source_url": u,
                    }]
        except Exception as e:
            print(f"[IMPORT][X-noapi] oembed error: {e}", flush=True)

    if not items:
        # Nothing retrievable through permitted public endpoints — do NOT try to
        # bypass X. Tell the user plainly.
        raise XFetchError(
            "Extracting this X post without the API isn't available (X does not "
            "expose it through its public embed endpoints). Enable the X API to import it.",
            "استخراج هذا المنشور من رابط X بدون API غير متاح حاليًا (المنصة لا تتيحه "
            "عبر نقاط التضمين العامة). فعّل X API لاستيراده.", 422)

    # Did we get more than the single post (i.e. any actual replies/context)?
    replies_available = len(items) > 1
    print(f"[IMPORT][X-noapi] extracted {len(items)} item(s), "
          f"replies_available={replies_available}", flush=True)
    return {
        "query": f"noapi-status:{tweet_id}",
        "items": items[:limit],
        "replies_available": replies_available,
        "note_ar": ("" if replies_available else
                    "تم استيراد المنشور نفسه فقط؛ جلب كامل الردود يتطلب X API."),
        "note_en": ("" if replies_available else
                    "Only the post itself was imported; full replies require the X API."),
    }
