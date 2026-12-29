"""The tests run in a throwaway home: nothing they do can reach your real settings, projects or login entries."""
import atexit
import os
import shutil
import tempfile

_home = tempfile.mkdtemp(prefix="alex-tests-")
atexit.register(shutil.rmtree, _home, True)
os.environ.update(HOME=_home, USERPROFILE=_home, APPDATA=os.path.join(_home, "AppData", "Roaming"),
                  LOCALAPPDATA=os.path.join(_home, "AppData", "Local"))
for _name in ("TROUPE_HOME", "TROUPE_FACE_URL", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "ANTHROPIC_API_KEY", "OPENAI_API_KEY",
              "GEMINI_API_KEY", "ALEX_API_KEY"):
    os.environ.pop(_name, None)

if os.name == "nt":                       # the tests move the home by setting HOME; Windows itself looks at USERPROFILE
    _expanduser = os.path.expanduser

    def _follow_home(path):
        text = os.fspath(path)
        home = os.environ.get("HOME")
        return home + text[1:] if home and isinstance(text, str) and (text == "~" or text[:2] in ("~/", "~\\")) else _expanduser(path)
    os.path.expanduser = _follow_home


def on_linux(case):
    """Run this test as on Linux, wherever it really runs (the other systems are tested in test_osal.py)."""
    from unittest import mock
    from troupe import osal
    patches = [mock.patch.object(osal, "OS", "linux")]
    if not hasattr(os, "getuid"):
        patches.append(mock.patch.object(os, "getuid", create=True, return_value=0))    # what os.stat reports on Windows
    for patch in patches:
        patch.start()
        case.addCleanup(patch.stop)


def symlink(target, link):
    """os.symlink, or skip the test: Windows only allows links in Developer Mode or to an administrator."""
    import unittest
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError) as exc:
        raise unittest.SkipTest(f"this system does not let us create symbolic links: {exc}")
