"""Control Room sampler: classification, allow-list, protected list, start-time guard, real act() on a spawned child."""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from tests import on_linux
from troupe.face import sysmon

UID = 4242


def write_proc(root, pid, name, ppid=1, argv=None, uid=UID, start=1000, cwd=None, ticks=(5, 5)):
    d = os.path.join(root, str(pid))
    os.makedirs(d, exist_ok=True)
    fields = ["S", str(ppid)] + ["0"] * 9 + [str(ticks[0]), str(ticks[1])] + ["0"] * 6 + [str(start), "0", "100"]
    with open(os.path.join(d, "stat"), "w") as fh:
        fh.write("%d (%s) %s\n" % (pid, name, " ".join(fields)))
    with open(os.path.join(d, "status"), "w") as fh:
        fh.write("Name:\t%s\nUid:\t%d\t%d\t%d\t%d\n" % (name, uid, uid, uid, uid))
    with open(os.path.join(d, "cmdline"), "wb") as fh:
        fh.write(b"\0".join(a.encode() for a in (argv or [name])) + b"\0")
    if cwd and os.name == "nt":
        with open(os.path.join(d, "cwd"), "w", encoding="utf-8") as fh:         # links need extra rights there; see Fixture
            fh.write(cwd)
    elif cwd:
        os.symlink(cwd, os.path.join(d, "cwd"))


def read_text(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


class Fixture(unittest.TestCase):
    def setUp(self):
        on_linux(self)
        if os.name == "nt":
            patch = mock.patch.object(sysmon.os, "readlink", read_text)
            patch.start()
            self.addCleanup(patch.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "proc")
        self.home = os.path.join(self.tmp.name, "home")
        self.proj = os.path.join(self.home, "proj")
        os.makedirs(self.proj)
        os.makedirs(self.root)
        self.saved = (sysmon.PROC_ROOT, sysmon.SYS_ROOT, sysmon.HOME_ROOT, sysmon.CURRENT_UID, sysmon.FACE_PID)
        sysmon.PROC_ROOT, sysmon.SYS_ROOT = self.root, os.path.join(self.tmp.name, "sys")
        sysmon.HOME_ROOT, sysmon.CURRENT_UID, sysmon.FACE_PID = self.home, UID, 777777
        os.environ["TROUPE_HOME"] = os.path.join(self.tmp.name, "th")
        sysmon._repo_cache.clear()
        write_proc(self.root, 1, "systemd", ppid=0, uid=0)

    def tearDown(self):
        sysmon.PROC_ROOT, sysmon.SYS_ROOT, sysmon.HOME_ROOT, sysmon.CURRENT_UID, sysmon.FACE_PID = self.saved
        os.environ.pop("TROUPE_HOME", None)
        self.tmp.cleanup()

    def add(self, pid, name, **kw):
        write_proc(self.root, pid, name, **kw)
        return sysmon._read_proc(pid)

    def cls(self, pid):
        table = {}
        raw = sysmon._read_proc(pid)
        table[pid] = raw
        return sysmon._enrich(raw, table, set())


class ClassifyTests(Fixture):
    def test_groups_and_actionable(self):
        self.add(10, "uvicorn", argv=["uvicorn", "app.main:app"])
        self.add(11, "celery", argv=["celery", "-A", "x", "worker"])
        self.add(12, "node", argv=["node", "vite"], cwd=self.proj)
        self.add(13, "claude", argv=["claude"])
        self.add(14, "cloudcode_cli", argv=["cloudcode_cli"])
        self.add(15, "python3", argv=["python3", "-m", "troupe", "alex"])
        self.add(16, "bash", argv=["bash"])
        for pid, group in ((10, "fastapi"), (11, "celery"), (12, "dev"), (13, "ai"), (14, "editor_helper"), (15, "troupe")):
            p = self.cls(pid)
            self.assertEqual((p["group"], p["actionable"]), (group, True), pid)
        p = self.cls(16)
        self.assertEqual((p["group"], p["actionable"]), ("system", False))

    def test_child_of_ai_is_ai(self):
        self.add(20, "claude", argv=["claude"])
        self.add(21, "weirdtool", ppid=20, argv=["weirdtool"])
        self.assertEqual(self.cls(21)["group"], "ai")

    def test_python_outside_home_is_system(self):
        self.add(22, "python3", argv=["python3", "x.py"], cwd=self.tmp.name)
        p = self.cls(22)
        self.assertEqual((p["group"], p["actionable"]), ("system", False))

    def test_root_and_other_user_never_actionable(self):
        self.add(30, "uvicorn", uid=0, argv=["uvicorn", "a:b"])
        self.add(31, "node", uid=1000, argv=["node", "x"], cwd=self.proj)
        self.add(32, "celery", uid=0, argv=["celery", "worker"])
        for pid in (30, 31, 32):
            self.assertFalse(self.cls(pid)["actionable"], pid)

    def test_protected_names_never_actionable(self):
        names = ["systemd", "gdm3", "gdm-session-worker", "gnome-shell", "gnome-session-binary", "Xorg", "Xwayland", "mutter",
                 "pipewire", "pipewire-pulse", "wireplumber", "pulseaudio", "dbus-daemon", "NetworkManager",
                 "wpa_supplicant", "forticlient", "fortitray", "openvpn", "wireguard-go", "wg-quick", "nordvpnd",
                 "s1-agent", "sentinelone", "crowdstrike", "falcond", "clamd", "ssh-agent", "gpg-agent",
                 "gnome-keyring-d", "apt-get", "dpkg", "snapd", "dockerd", "containerd"]
        for i, n in enumerate(names):
            pid = 100 + i
            self.add(pid, n, argv=[n, "uvicorn", "worker"], cwd=self.proj)
            p = self.cls(pid)
            self.assertFalse(p["actionable"], n)
            self.assertTrue(p["protected"], n)
        self.assertTrue(sysmon.PROTECTED_NAMES)

    def test_vscode_main_protected_helper_not(self):
        self.add(200, "code", argv=["/usr/share/code/code"])
        self.add(201, "cloudcode_cli", ppid=200, argv=["cloudcode_cli"])
        self.add(202, "code", ppid=200, argv=["/usr/share/code/code", "--type=renderer"])
        self.assertTrue(self.cls(200)["protected"])
        self.assertEqual((self.cls(201)["group"], self.cls(201)["actionable"]), ("editor_helper", True))
        self.assertFalse(self.cls(202)["actionable"])

    def test_child_of_protected_ancestor_is_protected(self):
        self.add(300, "gnome-shell")
        self.add(301, "bash", ppid=300)
        self.add(302, "node", ppid=301, argv=["node", "server.js"], cwd=self.proj)
        self.add(303, "uvicorn", ppid=1, argv=["uvicorn", "a:b"])
        p = self.cls(302)
        self.assertTrue(p["protected"])
        self.assertFalse(p["actionable"])
        self.assertTrue(self.cls(303)["actionable"])      # descent from systemd alone does not protect

    def test_face_server_and_its_ancestors(self):
        sysmon.FACE_PID = 400
        self.add(399, "bash", argv=["bash"])
        self.add(400, "python3", ppid=399, argv=["python3", "-m", "troupe", "face", "serve"], cwd=self.proj)
        self.add(401, "node", ppid=399, argv=["node", "x"], cwd=self.proj)
        self.assertFalse(sysmon.classify(self.cls(400))[1])
        faces = sysmon._face_pids()
        self.assertIn(399, faces)
        self.assertTrue(sysmon.is_protected(sysmon._read_proc(399), faces))
        self.assertFalse(sysmon.classify(dict(sysmon._read_proc(400), ancestors=[]))[1])
        # another face-serve process is also never actionable
        self.add(402, "python3", argv=["python3", "-m", "troupe", "face", "serve"], cwd=self.proj)
        self.assertFalse(self.cls(402)["actionable"])

    def test_act_refuses_protected_and_start_mismatch(self):
        self.add(500, "sshd-fake", argv=["x"])
        self.add(501, "gnome-shell", argv=["gnome-shell"])
        self.add(502, "uvicorn", argv=["uvicorn", "a:b"], start=2000)
        r = sysmon.act(501, 10.0, "stop")
        self.assertFalse(r["ok"])
        r = sysmon.act(502, 5.0, "stop")                    # real start is 20.0 s
        self.assertFalse(r["ok"])
        self.assertIn("start time", r["reason"])
        self.assertFalse(sysmon.act(999999, 1.0, "stop")["ok"])
        self.assertFalse(sysmon.act(502, 20.0, "explode")["ok"])
        with open(sysmon.log_path()) as fh:
            self.assertGreaterEqual(len(fh.readlines()), 4)

    def test_snapshot_over_fixture(self):
        self.add(600, "uvicorn", argv=["uvicorn", "a:b"], cwd=self.proj)
        self.add(601, "gdm3")
        with open(os.path.join(self.root, "loadavg"), "w") as fh:
            fh.write("0.50 0.60 0.70 1/100 5\n")
        with open(os.path.join(self.root, "uptime"), "w") as fh:
            fh.write("5000.0 100.0\n")
        sysmon._prev.update(t=0.0)
        snap = sysmon.snapshot()
        self.assertEqual([g["key"] for g in snap["groups"]][:2], ["fastapi", "celery"])
        fast = [g for g in snap["groups"] if g["key"] == "fastapi"][0]["tasks"][0]
        self.assertEqual((fast["pid"], fast["repo"], fast["actions"][0]), (600, "proj", "pause"))
        self.assertGreaterEqual(snap["protected_count"], 2)
        self.assertEqual(snap["host"]["load"], [0.5, 0.6, 0.7])
        sysmon._prev.update(t=0.0)


@unittest.skipUnless(os.path.isdir("/proc/self"), "reads the state of a real process from /proc")
class RealActTests(unittest.TestCase):
    """Spawn a harmless python sleeper under a temp 'project' dir and drive it through act()."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.saved = (sysmon.HOME_ROOT, sysmon.FACE_PID, sysmon.PROC_ROOT, sysmon.FORCE_AFTER)
        sysmon.PROC_ROOT = "/proc"
        sysmon.HOME_ROOT = os.path.realpath(self.tmp.name)
        sysmon.FACE_PID = 999999
        os.environ["TROUPE_HOME"] = os.path.join(self.tmp.name, "th")
        proj = os.path.join(self.tmp.name, "proj")
        os.makedirs(proj)
        self.child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], cwd=proj)
        time.sleep(0.3)

    def tearDown(self):
        self.child.kill()
        self.child.wait()
        sysmon.HOME_ROOT, sysmon.FACE_PID, sysmon.PROC_ROOT, sysmon.FORCE_AFTER = self.saved
        os.environ.pop("TROUPE_HOME", None)
        self.tmp.cleanup()

    def state(self):
        with open("/proc/%d/stat" % self.child.pid) as fh:
            s = fh.read()
        return s[s.rindex(")") + 2]

    def test_pause_resume_stop(self):
        raw = sysmon._read_proc(self.child.pid)
        if raw is None:
            self.skipTest("no /proc")
        table = {self.child.pid: raw}
        proc = sysmon._enrich(raw, table, set())
        if proc["protected"]:
            self.skipTest("test runner sits under a protected ancestor")
        self.assertIn(proc["group"], ("dev", "ai"))       # "ai" when the runner itself sits under claude/codex
        self.assertTrue(proc["actionable"])
        pid, start = self.child.pid, raw["start"]
        self.assertTrue(sysmon.act(pid, start, "pause")["ok"])
        time.sleep(0.2)
        self.assertEqual(self.state(), "T")
        self.assertTrue(sysmon.act(pid, start, "resume")["ok"])
        time.sleep(0.2)
        self.assertNotEqual(self.state(), "T")
        self.assertFalse(sysmon.act(pid, start, "force_stop")["ok"])      # no stop requested yet
        self.assertFalse(sysmon.act(pid, start + 5, "stop")["ok"])        # wrong start time
        self.assertTrue(sysmon.act(pid, start, "stop")["ok"])
        self.assertEqual(self.child.wait(timeout=5), -15)


if __name__ == "__main__":
    unittest.main()
