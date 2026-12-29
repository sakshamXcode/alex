"""Text in and out as UTF-8 on every OS. Windows still hands Python an old code page, where an emoji stops the program."""
import sys


def utf8():
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError, ValueError):      # no console, or a stand-in stream in a test
            pass
