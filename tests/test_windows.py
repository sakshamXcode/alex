"""What makes ALEX work on Windows. Every test runs on every system, unless it starts a real Windows program."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from troupe import bus, osal
from troupe.face import claude_chat

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Folder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        env = mock.patch.dict(os.environ, {"TROUPE_HOME": os.path.join(tmp.name, "troupe"), "HOME": tmp.name,
                                           "USERPROFILE": tmp.name})
        env.start()
        self.addCleanup(env.stop)

    def file(self, *parts, text=""):
        path = os.path.join(self.dir, *parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path


class ProgramTests(Folder):
    """A text from the user must never travel through cmd.exe, where "&" starts another command."""

    def as_windows(self):
        patch = mock.patch.object(osal, "OS", "windows")
        patch.start()
        self.addCleanup(patch.stop)

    def test_npm_shim_leads_to_the_real_program(self):
        self.as_windows()
        js = self.file("npm", "node_modules", "@openai", "codex", "bin", "codex.js")
        shim = self.file("npm", "codex.cmd", text='@ECHO off\nSET dp0=%~dp0\nIF EXIST "%dp0%\\node.exe" (SET "_prog=%dp0%\\node.exe")\n'
                                                  '"%_prog%"  "%dp0%\\node_modules\\@openai\\codex\\bin\\codex.js" %*\n')
        if os.sep == "/":
            self.skipTest("the shim names its program with backslashes")
        argv = osal.program(shim)
        self.assertEqual(os.path.basename(argv[0]).lower().replace(".exe", ""), "node")
        self.assertEqual(argv[1:], [js])

    def test_unknown_batch_file_is_refused(self):
        self.as_windows()
        with self.assertRaises(RuntimeError):
            osal.program(self.file("claude.cmd", text="@echo off\nstart something\n"))

    def test_scripts_get_their_interpreter_and_programs_stay(self):
        self.as_windows()
        self.assertEqual(osal.program("C:/x/claude.exe"), ["C:/x/claude.exe"])
        self.assertEqual(osal.program("C:/x/tool.py")[1:], ["C:/x/tool.py"])

    def test_other_systems_start_the_path_itself(self):
        with mock.patch.object(osal, "OS", "linux"):
            self.assertEqual(osal.program("/usr/bin/codex"), ["/usr/bin/codex"])

    @unittest.skipUnless(os.name == "nt", "starts a real .cmd file's program")
    def test_an_ampersand_in_a_text_stays_text(self):
        seen = self.file("tool.py", text="import json, sys\nprint(json.dumps(sys.argv[1:]))\n")
        shim = self.file("tool.cmd", text='@"%~dp0tool.py" %*\n')
        self.assertEqual(osal.program(shim)[1], seen)
        text = 'fix "this" & echo owned > owned.txt\nand 100% of that'
        out = subprocess.run([*osal.program(shim), text], capture_output=True, text=True, timeout=30, cwd=self.dir)
        self.assertEqual(json.loads(out.stdout), [text])
        self.assertFalse(os.path.exists(os.path.join(self.dir, "owned.txt")))


class FindClaudeTests(Folder):
    def test_newest_vscode_extension_is_found_without_a_terminal_install(self):
        for system, name in (("windows", "claude.exe"), ("linux", "claude"), ("macos", "claude")):
            for version in ("2.0.9", "2.0.14"):
                self.file(".vscode", "extensions", f"anthropic.claude-code-{version}-x64", "resources", "native-binary", name)
            with mock.patch.object(osal, "OS", system), mock.patch.object(claude_chat.shutil, "which", return_value=None):
                found = claude_chat.find_claude().replace("\\", "/")
            self.assertTrue(found.endswith(f"claude-code-2.0.14-x64/resources/native-binary/{name}"), found)


class SharedFileTests(Folder):
    def test_replace_waits_for_a_reader(self):
        old, new = self.file("state.json", text="old"), self.file("state.json.tmp", text="new")
        reader = open(old, encoding="utf-8")
        closing = threading.Timer(0.15, reader.close)
        closing.start()
        self.addCleanup(closing.join)
        osal.replace(new, old)
        with open(old, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "new")

    def test_replace_gives_up_with_the_error(self):
        calls = []

        def busy(src, dst):
            calls.append(src)
            raise PermissionError("in use")
        with mock.patch.object(osal, "OS", "windows"), mock.patch.object(osal.os, "replace", busy):
            start = time.monotonic()
            with self.assertRaises(PermissionError):
                osal.replace("a", "b", wait=0.1)
        self.assertGreater(len(calls), 1)
        self.assertLess(time.monotonic() - start, 5)

    def test_bus_lets_go_of_its_database(self):
        bus.register("one", kind="claude")
        bus.send("one", "two", "h\u00e9llo \U0001f44b")
        self.assertEqual(bus.inbox("two")[0]["body"], "h\u00e9llo \U0001f44b")
        os.replace(bus.paths.bus_db(), os.path.join(self.dir, "moved.db"))     # Windows refuses while anyone has it open

    def test_bus_forgets_a_failed_transaction(self):
        bus.register("one")
        with self.assertRaises(ZeroDivisionError):
            with bus._connect() as conn:
                conn.execute("DELETE FROM agents")
                1 / 0
        self.assertEqual([a["name"] for a in bus.who()], ["one"])


class HookCommandTests(Folder):
    def test_program_without_quotes(self):
        with mock.patch.object(osal, "OS", "windows"):
            self.assertEqual(osal.hook_shell_join(["C:\\py\\python.exe", "C:\\a b\\x.py", "hook"]), 'C:/py/python.exe "C:/a b/x.py" hook')
            self.assertEqual(osal.hook_shell_join(["C:\\no such\\python.exe", "hook"]), '"C:/no such/python.exe" hook')   # no short name

    @unittest.skipUnless(os.name == "nt", "the shell Claude Code uses for hooks when Git Bash is missing")
    def test_the_guard_runs_in_powershell(self):
        """PowerShell only prints a line that starts with a quote; Claude Code then refuses every tool call."""
        cfg = json.loads(claude_chat.face_settings(guard=True))
        guard = cfg["hooks"]["PreToolUse"][1]["hooks"][0]
        self.assertEqual(guard["onFailure"], "block")
        for cmd, refused in (("git push", True), ("Get-Location", False)):
            data = json.dumps({"session_id": "s", "cwd": self.dir, "tool_name": "PowerShell", "tool_input": {"command": cmd}}).encode()
            done = subprocess.run(["powershell", "-NoProfile", "-Command", guard["command"]], input=data, capture_output=True, timeout=60)
            self.assertEqual((done.returncode, b'"deny"' in done.stdout), (0, refused), (cmd, done.stdout, done.stderr))


class TextTests(Folder):
    def troupe(self, *args, data=None):
        env = dict(os.environ, PYTHONIOENCODING="", PYTHONUTF8="0", PYTHONDONTWRITEBYTECODE="1")
        return subprocess.run([sys.executable, os.path.join(ROOT, "bin", "troupe"), *args], capture_output=True, timeout=60,
                              cwd=self.dir, env=env, input=json.dumps(data, ensure_ascii=False).encode("utf-8") if data else b"")

    def test_emoji_go_in_and_out(self):
        sent = self.troupe("bus", "send", "a", "b", "done \u2705 caf\u00e9")
        self.assertEqual(sent.returncode, 0, sent.stderr.decode("utf-8", "replace"))
        got = self.troupe("bus", "inbox", "b")
        self.assertIn("done \u2705 caf\u00e9", got.stdout.decode("utf-8"))

    def test_a_curly_apostrophe_is_still_a_no(self):
        """In the old Windows code page "don\u2019t push" arrived garbled and read as "push"."""
        base = {"session_id": "s1", "cwd": self.dir}
        push = dict(base, tool_name="Bash", tool_input={"command": "git push  # \u201cship it\u201d \u23fa\ufe0f"})
        for text, refused in (("please don\u2019t push", True), ("push it \U0001f680", False),
                              ("looks good \U0001f44d but don\u2019t push", True)):
            self.assertEqual(self.troupe("hook", "prompt", data=dict(base, prompt=text)).returncode, 0)
            out = self.troupe("hook", "pretool", data=push)
            self.assertEqual(out.returncode, 0, out.stderr.decode("utf-8", "replace"))
            self.assertEqual(b'"deny"' in out.stdout, refused, text)


if __name__ == "__main__":
    unittest.main()
