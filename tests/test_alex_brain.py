import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from troupe.alex import brain, intents, memory, tools_mcp  # noqa: E402
from troupe.alex.workers import mail, news, scheduler, weather  # noqa: E402

CITY_ON = {"weather_enabled": True, "news_enabled": True, "lat": 10.5, "lon": 20.5, "city": "Testville"}

WEATHER_JSON = {"current_units": {"temperature_2m": "C"},
                "current": {"time": "2030-01-01T10:00", "temperature_2m": 21.5, "apparent_temperature": 20.0,
                            "weather_code": 2, "wind_speed_10m": 9.0, "precipitation": 0.0},
                "hourly": {"time": ["2030-01-01T%02d:00" % h for h in range(9, 18)],
                           "temperature_2m": [20 + h for h in range(9)], "weather_code": [0] * 9,
                           "precipitation_probability": [0, 0, 10, 70, 80, 0, 0, 0, 0]}}
GEO_JSON = {"results": [{"name": "Testville", "country": "Testland", "latitude": 1.5, "longitude": 2.5}]}
HN_TOP = [101, 102, 103]
HN_ITEMS = {101: {"id": 101, "title": "Synthetic story one", "url": "https://example.com/1", "score": 321, "time": 1900000000},
            102: {"id": 102, "title": "Ask: synthetic", "score": 5, "time": 1900000100},
            103: {"id": 103, "score": 1}}
RSS = b"<rss><channel><item><title>Release 9</title><link>https://example.org/r9</link></item></channel></rss>"


class FakeResp:
    def __init__(self, body):
        self.body = body if isinstance(body, bytes) else json.dumps(body).encode()

    def read(self, n=-1):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fake_urlopen(calls):
    def opener(url, timeout=None):
        url = url if isinstance(url, str) else url.full_url
        calls.append(url)
        if "geocoding-api" in url:
            return FakeResp(GEO_JSON)
        if "api.open-meteo.com" in url:
            return FakeResp(WEATHER_JSON)
        if url.endswith("topstories.json"):
            return FakeResp(HN_TOP)
        if "/item/" in url:
            return FakeResp(HN_ITEMS[int(url.rsplit("/", 1)[1].split(".")[0])])
        if url == "https://example.org/feed.xml":
            return FakeResp(RSS)
        raise AssertionError("unexpected network call " + url)
    return opener


class Stub(BaseHTTPRequestHandler):
    posts = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        Stub.posts.append((self.path, self.headers.get("X-Troupe-Token"), body))
        out = b'{"ok": true}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_GET(self):
        out = json.dumps({"news": {"items": [{"id": "hn:101", "title": "Synthetic story one", "url": "https://example.com/1"}]}}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


class Base(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        env = mock.patch.dict(os.environ, {"TROUPE_HOME": self.home})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(shutil.rmtree, self.home, True)
        self.settings = {}
        patch = mock.patch.object(tools_mcp, "load_settings", lambda: dict(tools_mcp.DEFAULTS, **self.settings))
        patch.start()
        self.addCleanup(patch.stop)


class IntentTests(Base):
    CASES = [
        ("move this left", "move", "news", {"direction": "left"}),
        ("move this right", "move", "news", {"direction": "right"}),
        ("move this up", "move", "news", {"direction": "up"}),
        ("move this down", "move", "news", {"direction": "down"}),
        ("move this to the other screen", "move", "news", {"screen": "other"}),
        ("Alex, move the weather to the right", "move", "weather", {"direction": "right"}),
        ("move mail left", "move", "mail", {"direction": "left"}),
        ("zoom this", "zoom", "news", {"mode": "toggle"}),
        ("zoom in", "zoom", "news", {"step": 1}),
        ("zoom out", "zoom", "news", {"step": -1}),
        ("bigger", "zoom", "news", {"step": 1}),
        ("make this smaller", "zoom", "news", {"step": -1}),
        ("make the weather bigger", "zoom", "weather", {"step": 1}),
        ("zoom the news", "zoom", "news", {"mode": "toggle"}),
        ("close weather", "close", "weather", {}),
        ("please close the inbox", "close", "mail", {}),
        ("remove dev news", "close", "news", {}),
        ("close this", "close", "news", {}),
        ("open my desk", "open", "desk", {}),
        ("open control room", "open", "control", {}),
        ("open workers", "open", "agents", {}),
        ("open notifications", "open", "notifications", {}),
        ("open briefing", "open", "briefing", {}),
        ("full screen flow board", "zoom", "flow_board", {"mode": "full"}),
        ("fullscreen this", "zoom", "news", {"mode": "full"}),
        ("go back", "back", None, {}),
        ("mute", "mute", "alex", {}),
        ("hey alex mute", "mute", "alex", {}),
    ]

    def test_table(self):
        for phrase, action, target, args in self.CASES:
            if action is None:
                continue
            got = intents.route(phrase, focus="news", brain_enabled=True)
            self.assertEqual(got["kind"], "ui", phrase)
            cmd = got["command"]
            self.assertEqual((cmd["action"], cmd["target"], cmd["args"]), (action, target, args), phrase)
        self.assertGreaterEqual(len([c for c in self.CASES if c[1]]), 25)

    def test_time(self):
        got = intents.route("what time is it", brain_enabled=True)
        self.assertEqual((got["kind"], got["command"]["action"], got["command"]["target"]), ("ui", "show", "clock"))
        self.assertRegex(got["command"]["args"]["text"], r"^\d\d:\d\d$")

    def test_this_without_focus(self):
        self.assertEqual(intents.route("close this", brain_enabled=True)["command"]["target"], "focus")

    def test_brain_vs_unknown(self):
        text = "take this news and find more on the same"
        got = intents.route(text, "news", brain_enabled=True)
        self.assertEqual((got["kind"], got["text"]), ("brain", text))
        self.assertLess(got["confidence"], intents.ASK_FIRST)
        self.assertEqual(intents.route(text, "news", brain_enabled=False)["kind"], "unknown")
        self.assertEqual(intents.route("summarise my mail", brain_enabled=True)["kind"], "brain")
        self.settings = {"brain_enabled": True}
        self.assertEqual(intents.route("tell me a joke")["kind"], "brain")
        self.settings = {}
        self.assertEqual(intents.route("tell me a joke")["kind"], "unknown")


class McpTests(Base):
    def rpc(self, method, params=None, msg_id=1):
        msg = {"jsonrpc": "2.0", "method": method, "id": msg_id}
        if params is not None:
            msg["params"] = params
        return tools_mcp.handle(msg)

    def call(self, name, args=None):
        res = self.rpc("tools/call", {"name": name, "arguments": args or {}})
        return json.loads(res["result"]["content"][0]["text"]), res

    def test_initialize_and_list(self):
        init = self.rpc("initialize", {})
        self.assertEqual(init["result"]["serverInfo"]["name"], "alex")
        names = {t["name"] for t in self.rpc("tools/list")["result"]["tools"]}
        for want in ("ui_move", "ui_zoom", "ui_resize", "ui_close", "ui_open", "ui_focus", "ui_layout", "ui_show", "ui_back",
                     "news_deepen", "mail_summary", "mail_thread", "mail_draft", "weather_now", "agents_list",
                     "agents_start", "agents_stop", "agents_message", "bus_send", "notify", "memory_remember", "memory_recall"):
            self.assertIn(want, names)
        self.assertIsNone(tools_mcp.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.assertEqual(self.rpc("nope")["error"]["code"], -32601)
        self.assertEqual(self.rpc("tools/call", {"name": "ui.nope"})["error"]["code"], -32602)

    def test_serve_stdio(self):
        stdin = io.StringIO(json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}) + "\nnot json\n")
        out = io.StringIO()
        tools_mcp.serve(stdin, out)
        lines = [json.loads(x) for x in out.getvalue().splitlines()]
        self.assertEqual(lines[0]["id"], 7)
        self.assertEqual(lines[1]["error"]["code"], -32700)

    def test_ui_zoom_posts_to_stub(self):
        Stub.posts = []
        server = HTTPServer(("127.0.0.1", 0), Stub)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        env = mock.patch.dict(os.environ, {"TROUPE_FACE_URL": f"http://127.0.0.1:{server.server_address[1]}",
                                           "TROUPE_FACE_TOKEN": "tok"})
        env.start()
        self.addCleanup(env.stop)
        data, res = self.call("ui.zoom", {"widget_id": "news", "args": {"step": 1}})
        self.assertEqual(data, {"ok": True})
        self.assertEqual(Stub.posts[0], ("/api/alex/ui", "tok", {"action": "zoom", "target": "news", "args": {"args": {"step": 1}}}))
        self.call("ui_show", {"kind": "card", "data": {"a": 1}})
        self.assertEqual(Stub.posts[1][2], {"action": "show", "target": "card", "args": {"kind": "card", "data": {"a": 1}}})
        # news.deepen: off without brain, a bus task + notification with it
        self.assertIn("off", self.call("news.deepen", {"item_id": "hn:101"})[0])
        self.settings = {"brain_enabled": True}
        self.assertIn("alex setup", self.call("news.deepen", {"item_id": "hn:101"})[0]["off"])   # no consent yet
        self.settings = {"brain_enabled": True, "consent_launch_agents": True}
        data, _ = self.call("news.deepen", {"item_id": "hn:101"})
        self.assertEqual(data["title"], "Synthetic story one")
        self.assertEqual(Stub.posts[-1][0], "/api/alex/event")
        self.assertEqual(Stub.posts[-1][2]["kind"], "notification")

    def test_face_down_is_in_band(self):
        with mock.patch.dict(os.environ, {"TROUPE_FACE_URL": "http://127.0.0.1:9"}):
            data, _ = self.call("ui_back")
        self.assertFalse(data["ok"])

    def test_requires_tap(self):
        for name, args in (("agents.stop", {"id": "s1"}), ("agents.start", {"task": "x"}), ("build_feature", {"request": "x"}),
                           ("start_job", {"title": "t", "brief": "b"}), ("ask_claude_code", {"text": "hi"}),
                           ("tracker_create", {"name": "bike"})):
            self.assertIn("enable with `alex setup`", self.call(name, args)[0]["off"])     # consent defaults to No
        self.settings = {"consent_control_stop": True, "consent_launch_agents": True}
        data, _ = self.call("agents.stop", {"id": "s1"})
        self.assertTrue(data["requires_tap"])
        self.assertEqual(data["suggested"], "agents.stop")
        data, _ = self.call("agents.start", {"task": "x"})
        self.assertTrue(data["requires_tap"])

    def test_mail_off_and_not_configured(self):
        for name in ("mail.summary", "mail.thread", "mail.draft"):
            self.assertIn("enable with `alex setup`", self.call(name, {"id": "1"})[0]["off"])
        self.settings = {"consent_mail": True}
        self.assertEqual(self.call("mail.draft", {"id": "1"})[0], {"off": "Mail route not chosen"})
        self.settings = {"mail_route": "graph", "consent_mail": True}
        data, res = self.call("mail.summary")
        self.assertFalse(data["ok"])
        self.assertTrue(res["result"]["isError"])

    def test_memory_and_bus(self):
        self.call("memory.remember", {"text": "likes tea", "key": "drink"})
        self.assertEqual(self.call("memory.recall", {"query": "tea"})[0]["notes"][0]["key"], "drink")
        sent, _ = self.call("bus.send", {"to": "bob", "body": "hi"})
        self.assertEqual(sent["to"], "bob")


class MemoryTests(Base):
    def test_cap_and_forget(self):
        for i in range(memory.CAP + 5):
            memory.remember(f"note {i}", key=f"k{i}")
        notes = memory.recall("", limit=1000)["notes"]
        self.assertEqual(len(notes), memory.CAP)
        self.assertEqual(notes[0]["key"], f"k{memory.CAP + 4}")
        self.assertTrue(memory.forget("k104")["ok"])
        self.assertFalse(memory.forget("zzz")["ok"])
        self.assertFalse(memory.remember("  ")["ok"])


class WorkerTests(Base):
    def test_weather_parse_and_off(self):
        self.assertIn("off", weather.run_once({}))
        calls = []
        with mock.patch("urllib.request.urlopen", fake_urlopen(calls)):
            out = weather.run_once(CITY_ON)
        self.assertEqual(out["now"]["temp"], 21.5)
        self.assertEqual(out["now"]["text"], "partly cloudy")
        self.assertEqual(len(out["next"]), 6)
        self.assertTrue(out["rain_alert"])
        self.assertEqual(len(calls), 1)
        self.assertIn("latitude=10.5", calls[0])

    def test_weather_geocodes_only_without_latlon(self):
        calls = []
        with mock.patch("urllib.request.urlopen", fake_urlopen(calls)):
            out = weather.run_once({"weather_enabled": True, "city": "Testville"})
            self.assertEqual(out["place"], "Testville, Testland")
            self.assertEqual(len(calls), 2)
            self.assertIn("geocoding-api", calls[0])
            self.assertIn("latitude=1.5", calls[1])
            calls.clear()
            self.assertIn("off", weather.run_once({"weather_enabled": True}))   # no city, no lat/lon: never an IP lookup
            self.assertEqual(calls, [])

    def test_weather_country_filter_can_be_overridden_by_explicit_place(self):
        calls = []
        with mock.patch("urllib.request.urlopen", fake_urlopen(calls)):
            weather.geocode("Bangalore", "IN")
            self.assertIn("countryCode=IN", calls[0])
            self.assertIn("name=Bengaluru", calls[0])
            calls.clear()
            weather.geocode("London, UK", "IN")
            self.assertNotIn("countryCode=IN", calls[0])

    def test_news_parse(self):
        self.assertIn("off", news.run_once({}))
        calls = []
        with mock.patch("urllib.request.urlopen", fake_urlopen(calls)):
            out = news.run_once({"news_enabled": True, "news_feeds": ["hn", "https://example.org/feed.xml"]})
        titles = [i["title"] for i in out["items"]]
        self.assertEqual(titles, ["Ask: synthetic", "Synthetic story one", "Release 9"])   # newest first; id 103 has no title, skipped
        first = out["items"][1]
        self.assertEqual((first["id"], first["score"], first["time"], first["url"]), ("hn:101", 321, 1900000000, "https://example.com/1"))
        self.assertIn("item?id=102", out["items"][0]["url"])
        self.assertEqual(out["errors"], [])

    def test_feed_with_entities_skipped(self):
        evil = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><rss><channel><item><title>&a;</title></item></channel></rss>'
        self.assertEqual(news.parse_feed(evil, "x"), [])

    def test_mail(self):
        self.assertEqual(mail.run_once({"mail_route": "off"}), {"off": "Mail route not chosen"})
        for route in ("m365_connector", "graph"):
            with self.assertRaises(mail.NotConfigured) as cm:
                mail.run_once({"mail_route": route})
            self.assertIn(route, str(cm.exception))

    def test_scheduler(self):
        posts = []
        s = scheduler.Scheduler(post=lambda w, d: posts.append((w, d)),
                                settings_fn=lambda: {"weather_enabled": True, "news_enabled": True, "mail_route": "off"})
        with mock.patch.object(weather, "run_once", return_value={"now": {"temp": 22}}), \
                mock.patch.object(news, "run_once", return_value={"items": []}):
            self.assertEqual(s.run_once("open-1"), ["weather", "news"])
            self.assertEqual(s.run_once("open-1"), [])
            self.assertEqual(s.run_once("open-2"), ["weather", "news"])
        self.assertEqual([name for name, _ in posts], ["weather", "news", "weather", "news"])

    def test_scheduler_worker_failure_in_band(self):
        posts = []
        s = scheduler.Scheduler(post=lambda w, d: posts.append((w, d)), settings_fn=lambda: {})
        with mock.patch.object(weather, "run_once", side_effect=OSError("boom")):
            data = s.run_worker("weather", {})
        self.assertFalse(data["ok"])
        self.assertEqual(posts[0][0], "weather")


class BrainTests(Base):
    def test_run_exits_when_disabled(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), mock.patch.object(brain.claude_chat.ClaudeChat, "start") as start:
            self.assertEqual(brain.run([]), 0)
        self.assertIn("off", buf.getvalue())
        start.assert_not_called()

    def test_token_meter_cap(self):
        day = ["2030-01-01"]
        m = brain.TokenMeter(cap=100, today=lambda: day[0])
        self.assertFalse(m.reached())
        m.add({"input_tokens": 40, "output_tokens": 30, "cache_creation_input_tokens": 10})
        self.assertEqual(m.used, 80)
        self.assertFalse(m.reached())
        m.add({"input_tokens": 20})
        self.assertTrue(m.reached())
        day[0] = "2030-01-02"
        self.assertFalse(m.reached())                     # new day, fresh budget
        self.assertFalse(brain.TokenMeter(cap=0, today=lambda: day[0]).reached())
        self.assertEqual(brain.tokens_from_usage(None), 0)

    def test_cap_stops_session_and_notifies(self):
        sent, posts = [], []

        class FakeChat:
            def __init__(self, hub, settings, prompt):
                self.hub, self.prompt = hub, prompt

            def start(self, cwd, **kw):
                self.kw = (cwd, kw)
                return "c1"

            def send(self, chat_id, text):
                sent.append(text)

            def close(self, chat_id):
                sent.append("closed")

        self.settings = {"daily_token_cap": 50}
        with mock.patch.object(brain.providers, "choose", return_value="claude"):
            b = brain.Brain(tools_mcp.load_settings(), chat_factory=FakeChat, post=lambda *a, **k: posts.append((a, k)))
        b.start()
        self.assertEqual(b.chat.kw[0], os.path.expanduser("~"))
        self.assertEqual(b.chat.kw[1]["mode"], "manual")
        self.assertIn("ALEX", b.chat.prompt)
        with mock.patch.object(tools_mcp, "notify") as note:
            self.assertTrue(b.say("hello"))
            b.hub.emit({"kind": "turn_end", "data": {"usage": {"input_tokens": 60}}})
            self.assertTrue(b.capped)
            note.assert_called_once()
            self.assertEqual(note.call_args[1]["level"], "warn")
            self.assertFalse(b.say("more"))
        self.assertEqual(sent, ["hello", "closed"])

    def test_poll_reads_bus_forward(self):
        sent = []

        class FakeChat:
            def __init__(self, *a):
                pass

            def start(self, cwd, **kw):
                return "c"

            def send(self, cid, text):
                sent.append(text)

        with mock.patch.object(brain.providers, "choose", return_value="claude"):
            b = brain.Brain(tools_mcp.load_settings(), chat_factory=FakeChat, post=lambda *a, **k: None)
        b.start()
        with mock.patch.object(brain, "ensure_running", return_value=True):
            brain.forward("zoom the news")
        self.assertEqual(b.poll(), 1)
        self.assertEqual(sent, ["zoom the news"])
        self.assertEqual(b.poll(), 0)

    def test_alexchat_args_add_orders_and_tools(self):
        chat = brain.AlexChat(None, {"claude_bin": "/bin/true", "approval_route": "mcp_tool"}, "standing orders")
        args = chat._args({"resumed": False, "session_id": "s", "opts": {"mode": "manual"}, "add_dirs": [], "fork": False, "forked": False})
        self.assertIn("--append-system-prompt", args)
        self.assertEqual(args[args.index("--append-system-prompt") + 1], "standing orders")
        self.assertEqual(args[args.index("--permission-mode") + 1], "manual")
        cfgs = [json.loads(args[i + 1]) for i, a in enumerate(args) if a == "--mcp-config"]
        self.assertIn("alex", cfgs[-1]["mcpServers"])


if __name__ == "__main__":
    unittest.main()


class BrainProcessTests(Base):
    def test_pid_must_be_a_real_brain_argv(self):
        from troupe.alex import brain
        self.assertTrue(brain._is_brain_argv(["/usr/bin/python3", "-m", "troupe", "alex", "brain"]))
        self.assertFalse(brain._is_brain_argv(["bash", "-c", "python3 -m troupe alex brain"]))
        self.assertFalse(brain._is_brain_argv([]))
        self.assertFalse(brain._is_brain_pid(os.getpid()))          # alive but not a brain
        self.assertFalse(brain._is_brain_pid(2 ** 22 + 12345))      # dead

    def test_forward_off_gives_reason(self):
        from troupe.alex import brain
        self.assertFalse(brain.forward("hello"))
        self.assertIn("switched off", brain.last_error)

    def test_tell_posts_alex_transcript(self):
        from troupe.alex import brain
        seen = []
        brain.tell("Four.", post=lambda kind, summary="", **d: seen.append((kind, d)))
        self.assertEqual(seen[0][0], "transcript")
        self.assertEqual((seen[0][1]["who"], seen[0][1]["text"], seen[0][1]["final"]), ("alex", "Four.", True))

    def test_mute_stamp_and_stale(self):
        from troupe.alex import settings
        cfg = settings.load()
        self.assertFalse(settings.mute_is_stale(cfg))
        settings.set_value("muted", True)
        cfg = settings.load()
        self.assertEqual(cfg["muted_at"], time.strftime("%Y-%m-%d"))
        self.assertFalse(settings.mute_is_stale(cfg))
        self.assertTrue(settings.mute_is_stale(cfg, today="2099-01-01"))
        self.assertTrue(settings.mute_is_stale({"muted": True}))
        settings.set_value("muted", False)
        self.assertEqual(settings.load()["muted_at"], "")
