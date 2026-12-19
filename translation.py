# -*- coding: utf-8 -*-
"""Server-side language detection + translation (v13.1).

    detect_and_translate(text, target="ar")
        -> {"translated": "...", "detected_lang": "en", "ok": True}

v13.1 changes:
* POST instead of GET, so long comments don't exceed the URL length limit.
* Up to `retries` attempts with increasing back-off (handles 429 / timeouts).
* Every failure is still soft: ok=False and the original text is kept.
"""
import json
import time

import requests

TRANSLATE_URL = "https://translate.googleapis.com/translate_a/single"
TIMEOUT = 12
_cache = {}  # (text, target) -> result dict


def _has_arabic(s: str) -> bool:
    return any("\u0600" <= ch <= "\u06FF" for ch in s or "")


def detect_and_translate(text: str, target: str = "ar", retries: int = 1) -> dict:
    """Detect the language of `text` and translate it to `target`.

    Returns {"translated": str|None, "detected_lang": str|None, "ok": bool}."""
    text = (text or "").strip()
    if not text:
        return {"translated": None, "detected_lang": None, "ok": False}
    key = (text, target)
    if key in _cache:
        return _cache[key]
    # Cheap local shortcut: purely Arabic text asked to become Arabic.
    if target == "ar" and _has_arabic(text) and not any(c.isascii() and c.isalpha() for c in text):
        result = {"translated": text, "detected_lang": "ar", "ok": True}
        _cache[key] = result
        return result

    result = {"translated": None, "detected_lang": None, "ok": False}
    for attempt in range(max(1, retries)):
        try:
            r = requests.post(
                TRANSLATE_URL,
                params={"client": "gtx", "sl": "auto", "tl": target, "dt": "t"},
                data={"q": text},
                timeout=TIMEOUT,
            )
            r.raise_for_status()
            data = r.json()
            translated = "".join(seg[0] for seg in (data[0] or []) if seg and seg[0])
            detected = data[2] if len(data) > 2 and isinstance(data[2], str) else None
            if translated:
                result = {"translated": translated, "detected_lang": detected, "ok": True}
                break
        except (requests.RequestException, ValueError, KeyError, IndexError, json.JSONDecodeError) as e:
            print(f"[translate] attempt {attempt + 1}/{retries} failed ({target}): {e}")
        if attempt < retries - 1:
            time.sleep(1.5 * (attempt + 1))  # back-off

    if result["ok"]:
        _cache[key] = result
        if len(_cache) > 5000:  # keep the cache bounded
            _cache.clear()
    return result


def to_english(text: str) -> str:
    """Translate to English for the sentiment engine; falls back to the
    original text if translation is unavailable (never raises)."""
    res = detect_and_translate(text, target="en")
    return res["translated"] if res["ok"] else text
