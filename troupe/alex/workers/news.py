"""Dev-news worker: Hacker News, any RSS/Atom URL, github:<owner>/<repo> releases, reddit:<sub>, devto:<tag>.

Items are merged, de-duplicated and sorted newest first, each with a source label. No AI summary here. Stdlib only.
"""
import email.utils
import json
import re
import time
import urllib.request
import xml.etree.ElementTree as ET

HN = "https://hacker-news.firebaseio.com/v0"
TOP = 10
TIMEOUT = 10
MAX_BYTES = 1024 * 1024
CACHE_SECONDS = 600   # a second open_up within 10 minutes reuses the answer; settings["_force"] (explicit refresh) skips it
DEFAULT_FEEDS = ["hn", "github:anthropics/claude-code", "github:openai/codex", "reddit:programming"]
UA = "troupe-alex-news/1.0"
NAME_RE = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9._-]{0,99}$")
_cache = {}


def _get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=TIMEOUT) as resp:
        return resp.read(MAX_BYTES)


def hn_items(limit=TOP):
    ids = json.loads(_get(f"{HN}/topstories.json").decode("utf-8", "replace"))[:limit]
    out = []
    for item_id in ids:
        try:
            it = json.loads(_get(f"{HN}/item/{item_id}.json").decode("utf-8", "replace")) or {}
        except Exception:
            continue   # one bad story never loses the rest
        if it.get("title"):
            out.append({"id": f"hn:{it.get('id', item_id)}", "title": it["title"],
                        "url": it.get("url") or f"https://news.ycombinator.com/item?id={item_id}",
                        "score": it.get("score", 0), "time": it.get("time"), "source": "hn"})
    return out


def parse_feed(raw, source, limit=5):
    """RSS 2.0 or Atom bytes -> items. Documents with DTD/entities are skipped (entity-expansion guard)."""
    if b"<!DOCTYPE" in raw[:2048].upper() or b"<!ENTITY" in raw.upper():
        return []
    root = ET.fromstring(raw)
    out = []
    for node in list(root.iter("item")) + list(root.iter("{http://www.w3.org/2005/Atom}entry")):
        title = (node.findtext("title") or node.findtext("{http://www.w3.org/2005/Atom}title") or "").strip()
        link = (node.findtext("link") or "").strip()
        if not link:
            atom = node.find("{http://www.w3.org/2005/Atom}link")
            link = atom.get("href", "") if atom is not None else ""
        if title:
            out.append({"id": f"{source}:{link or title}"[:200], "title": title, "url": link, "score": None,
                        "time": (node.findtext("pubDate") or node.findtext("{http://www.w3.org/2005/Atom}updated") or ""),
                        "source": source})
        if len(out) >= limit:
            break
    return out


def feed_url(spec):
    """(label, url) for a feed spec, or None when it is not understood."""
    spec = str(spec).strip()
    if spec.startswith(("http://", "https://")):
        return spec.split("/")[2], spec
    kind, _, rest = spec.partition(":")
    if kind == "github" and re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,99}/[A-Za-z0-9_-][A-Za-z0-9._-]{0,99}", rest):
        return "github:" + rest, f"https://github.com/{rest}/releases.atom"
    if kind == "reddit" and NAME_RE.match(rest):
        return "r/" + rest, f"https://www.reddit.com/r/{rest}/.rss"
    if kind == "devto" and NAME_RE.match(rest):
        return "dev.to/" + rest, f"https://dev.to/feed/tag/{rest}"
    return None


def _epoch(value):
    """HN epoch, RFC 822 or ISO 8601 -> epoch seconds (0 when unknown)."""
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value or "").strip()
    if not text:
        return 0
    try:
        return int(email.utils.parsedate_to_datetime(text).timestamp())
    except (TypeError, ValueError):
        pass
    try:
        import datetime
        return int(datetime.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return 0


def merge(items):
    """De-duplicate by URL (else title), newest first; a missing time sorts last."""
    seen, out = set(), []
    for it in sorted(items, key=lambda i: _epoch(i.get("time")), reverse=True):
        key = (it.get("url") or it.get("title") or "").strip().casefold().rstrip("/")
        if key in seen:
            continue
        seen.add(key)
        out.append(it)
    return out


def clear_cache():
    _cache.clear()


def run_once(settings):
    if not settings.get("news_enabled"):
        return {"off": "News is off (news_enabled is false)"}
    feeds = list(settings.get("news_feeds") or DEFAULT_FEEDS)
    key = tuple(map(str, feeds))
    hit = _cache.get(key)
    if hit and not settings.get("_force") and time.monotonic() - hit[0] < CACHE_SECONDS:
        return hit[1]
    items, errors = [], []
    for feed in feeds:
        try:
            if feed == "hn":
                items += hn_items()
                continue
            spec = feed_url(feed)
            if not spec:
                errors.append(f"{feed}: not understood (use hn, a feed URL, github:owner/repo, reddit:sub or devto:tag)")
                continue
            items += parse_feed(_get(spec[1]), spec[0])
        except Exception as exc:   # a dead feed is noted, never fatal
            errors.append(f"{feed}: {exc}")
    out = {"items": merge(items), "errors": errors}
    if out["items"]:   # only a real result is reused; an empty/failed fetch retries next time
        _cache[key] = (time.monotonic(), out)
    return out
