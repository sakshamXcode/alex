import json
import os
import tempfile
import unittest
from unittest import mock

from troupe.alex import locate, settings
from troupe.alex.workers import news, scheduler, weather


class Resp:
    def __init__(self, body):
        self.body = body if isinstance(body, bytes) else body.encode()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n=-1):
        return self.body


def atom(*rows):
    entries = "".join(f"<entry><title>{t}</title><link href='{u}'/><updated>{d}</updated></entry>" for t, u, d in rows)
    return f"<?xml version='1.0'?><feed xmlns='http://www.w3.org/2005/Atom'>{entries}</feed>".encode()


def rss(*rows):
    items = "".join(f"<item><title>{t}</title><link>{u}</link><pubDate>{d}</pubDate></item>" for t, u, d in rows)
    return f"<?xml version='1.0'?><rss><channel>{items}</channel></rss>".encode()


FEEDS = {
    "https://github.com/anthropics/claude-code/releases.atom": atom(
        ("v2.0", "https://gh/rel/2", "2026-11-10T10:00:00Z"), ("v1.9", "https://gh/rel/1", "2026-11-01T10:00:00Z")),
    "https://www.reddit.com/r/programming/.rss": atom(
        ("Reddit post", "https://r/1", "2026-11-12T10:00:00+00:00"), ("v2.0 again", "https://gh/rel/2/", "2026-11-10T11:00:00Z")),
    "https://dev.to/feed/tag/python": rss(("Dev post", "https://dev.to/p", "Tue, 03 Nov 2026 08:00:00 GMT")),
    "https://example.org/feed.xml": rss(("Plain rss", "https://example.org/x", "Mon, 09 Nov 2026 08:00:00 GMT")),
}


def opener(calls):
    def fake(req, timeout=None):
        url = req if isinstance(req, str) else req.full_url
        calls.append(url)
        if url in FEEDS:
            return Resp(FEEDS[url])
        raise OSError("dead feed " + url)
    return fake


class NewsSourceTests(unittest.TestCase):
    def setUp(self):
        news.clear_cache()
        weather.clear_cache()

    def test_feed_url_specs(self):
        self.assertEqual(news.feed_url("github:openai/codex")[1], "https://github.com/openai/codex/releases.atom")
        self.assertEqual(news.feed_url("reddit:programming")[1], "https://www.reddit.com/r/programming/.rss")
        self.assertEqual(news.feed_url("devto:python")[1], "https://dev.to/feed/tag/python")
        self.assertEqual(news.feed_url("https://example.org/feed.xml")[0], "example.org")
        self.assertIsNone(news.feed_url("github:../etc"))
        self.assertIsNone(news.feed_url("ftp://nope"))

    def test_merged_deduped_newest_first_with_labels(self):
        calls = []
        cfg = {"news_enabled": True, "news_feeds": ["github:anthropics/claude-code", "reddit:programming", "devto:python",
                                                      "https://example.org/feed.xml", "github:gone/missing", "bogus:x"]}
        with mock.patch("urllib.request.urlopen", opener(calls)):
            out = news.run_once(cfg)
        titles = [i["title"] for i in out["items"]]
        self.assertEqual(titles, ["Reddit post", "v2.0 again", "Plain rss", "Dev post", "v1.9"])   # same URL (trailing slash) collapsed, newest first
        self.assertEqual({i["title"]: i["source"] for i in out["items"]}["Reddit post"], "r/programming")
        self.assertEqual({i["title"]: i["source"] for i in out["items"]}["v1.9"], "github:anthropics/claude-code")
        self.assertEqual(len(out["errors"]), 2)   # one dead feed + one unknown spec, neither fatal

    def test_default_feeds(self):
        self.assertEqual(news.DEFAULT_FEEDS, ["hn", "github:anthropics/claude-code", "github:openai/codex", "reddit:programming"])


class WidgetOnceTests(unittest.TestCase):
    def setUp(self):
        news.clear_cache()
        weather.clear_cache()

    def test_second_open_reuses_cache_until_forced_or_expired(self):
        calls = []
        cfg = {"news_enabled": True, "news_feeds": ["https://example.org/feed.xml"]}
        with mock.patch("urllib.request.urlopen", opener(calls)):
            news.run_once(cfg)
            news.run_once(cfg)
            self.assertEqual(len(calls), 1)
            news.run_once(dict(cfg, _force=True))
            self.assertEqual(len(calls), 2)
            with mock.patch("time.monotonic", return_value=time_far()):
                news.run_once(cfg)
            self.assertEqual(len(calls), 3)

    def test_weather_cache(self):
        body = json.dumps({"current": {"time": "t0", "temperature_2m": 20}, "hourly": {"time": ["t0"]}}).encode()
        calls = []

        def fake(req, timeout=None):
            calls.append(req if isinstance(req, str) else req.full_url)
            return Resp(body)
        cfg = {"weather_enabled": True, "lat": 1.0, "lon": 2.0, "city": "X"}
        with mock.patch("urllib.request.urlopen", fake):
            weather.run_once(cfg)
            weather.run_once(cfg)
            self.assertEqual(len(calls), 1)
            weather.run_once(dict(cfg, _force=True))
            self.assertEqual(len(calls), 2)

    def test_no_timer_fetches_widgets(self):
        src = open(scheduler.__file__, encoding="utf-8").read()
        for banned in ("Timer(", "sched.", "while True", "time.sleep", "setInterval"):
            self.assertNotIn(banned, src)
        calls = []
        with mock.patch("urllib.request.urlopen", opener(calls)):
            scheduler.Scheduler(post=lambda *a: None, settings_fn=lambda: {})   # building one fetches nothing
        self.assertEqual(calls, [])


def time_far():
    import time
    return time.monotonic() + news.CACHE_SECONDS + 5


class LocateTests(unittest.TestCase):
    def run_in_home(self, cfg, **kw):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"TROUPE_HOME": tmp, "HOME": tmp}):
            os.makedirs(os.path.dirname(settings.settings_path()), exist_ok=True)
            base = settings.load()
            base.update(cfg)
            settings.save(base)
            res = locate.locate(**kw)
            return res, settings.load()

    def test_settings_city_kept_no_calls(self):
        def boom():
            raise AssertionError("must not be asked")
        res, cfg = self.run_in_home({"city": "Lisbon"}, tz_fn=lambda: "Asia/Kolkata", ip_fn=boom)
        self.assertEqual((res["source"], res["saved"], cfg["city"]), ("settings", False, "Lisbon"))

    def test_timezone_path_saves_source_and_date_without_network(self):
        def boom():
            raise AssertionError("no IP call when the timezone maps")
        res, cfg = self.run_in_home({}, tz_fn=lambda: "Asia/Kolkata", ip_fn=boom)
        self.assertEqual((res["source"], res["region"]), ("timezone", "Asia"))
        self.assertEqual((cfg["city"], cfg["location_source"]), ("New Delhi", "timezone"))
        self.assertTrue(cfg["location_date"])

    def test_one_ip_call_when_timezone_unknown_and_failure_is_soft(self):
        calls = []

        def ip():
            calls.append(1)
            return {"city": "Ipville", "lat": 1.5, "lon": 2.5, "country_code": "ZZ"}
        res, cfg = self.run_in_home({}, tz_fn=lambda: "Etc/UTC", ip_fn=ip)
        self.assertEqual((res["source"], cfg["location_source"], len(calls)), ("ip", "ip", 1))

        def down():
            raise OSError("offline")
        res, _ = self.run_in_home({}, tz_fn=lambda: "", ip_fn=down)
        self.assertEqual((res["source"], res["saved"]), ("none", False))

    def test_refresh_looks_again_and_run_argv(self):
        res, cfg = self.run_in_home({"city": "Old"}, refresh=True, tz_fn=lambda: "Europe/London", ip_fn=lambda: None)
        self.assertEqual(cfg["city"], "London")
        self.assertEqual(locate.run(["--bad"]), 2)


if __name__ == "__main__":
    unittest.main()
