"""`troupe scrub` - scan files for private data before publishing. Stdlib only, no network.

Kinds reported: ipv4, email, uri, secret, home_path, term.
A line containing `scrub:allow` is skipped. Exit code 1 when anything is found.
"""
import json
import math
import os
import re
import sys

from . import paths

SKIP_DIRS = {".git", "__pycache__"}
SKIP_REL = (os.path.join(".troupe", "state"), os.path.join(".troupe", "runs"))
MAX_BYTES = 2 * 1024 * 1024
ALLOW_MARK = "scrub:allow"
TERMS_FILE = "scrub_terms.txt"

IPV4 = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?!\.?\d)")
VERSION_CTX = re.compile(r"(?:\bv|\bver|\bversion|\brelease|==|>=|<=|~=|!=|\bpython|\bnode)\s*$", re.I)
EMAIL = re.compile(r"(?<![\w.%+-])([A-Za-z0-9._%+-]+)@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
EMAIL_OK_DOMAINS = {"example.com", "example.org", "example.net"}
EMAIL_OK_LOCAL = {"noreply", "no-reply"}
DB_URI = re.compile(
    r"\b(mongodb(?:\+srv)?|postgres(?:ql)?|redis|rediss|mysql|amqps?)://([^\s'\"<>)\]]*)", re.I)
CRED_URI = re.compile(r"\b[a-z][a-z0-9+.-]*://([^/\s:@'\"]+):([^/\s@'\"]+)@", re.I)
LOCAL_HOSTS = ("localhost", "127.", "0.0.0.0", "::1", "[::1]", "host.docker.internal")
PRIVATE_KEY = re.compile("-----BEGIN (?:[A-Z]+ )*PRIVATE" + " KEY")
SECRET_PATTERNS = [
    re.compile(r"\bsk-ant-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bxox[bp]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"),
]
ASSIGN = re.compile(
    r"\b[A-Za-z0-9_]*(?:KEY|TOKEN|SECRET)[A-Za-z0-9_]*\s*[=:]\s*[\"']?([A-Za-z0-9_\-+/=.]{20,})", re.I)
HOME_PATH = re.compile(r"/(?:home|Users)/([A-Za-z0-9._-]+)/")
HOME_OK = {"user", "username", "you", "yourname", "me", "name", "runner", "shared"}


def _entropy(text):
    counts = {}
    for ch in text:
        counts[ch] = counts.get(ch, 0) + 1
    return -sum((n / len(text)) * math.log2(n / len(text)) for n in counts.values())


def _private_ip(parts):
    a, b = parts[0], parts[1]
    return (a in (0, 10, 127) or (a == 192 and b == 168) or (a == 172 and 16 <= b <= 31)
            or (a == 169 and b == 254))


def load_terms(path):
    """Read one case-insensitive term per line; blank lines and #comments ignored."""
    terms = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith("#"):
                    terms.append(line)
    except OSError:
        pass
    return terms


def _scan_line(line, terms_lower):
    """Yield (kind, matched_text) for one line."""
    for m in IPV4.finditer(line):
        parts = [int(p) for p in m.group(1).split(".")]
        if any(p > 255 for p in parts) or _private_ip(parts):
            continue
        if VERSION_CTX.search(line[:m.start()]):
            continue
        yield "ipv4", m.group(1)
    for m in EMAIL.finditer(line):
        local, domain = m.group(1).lower(), m.group(2).lower()
        if domain in EMAIL_OK_DOMAINS or local in EMAIL_OK_LOCAL:
            continue
        yield "email", m.group(0)
    for m in DB_URI.finditer(line):
        rest = m.group(2)
        host = rest.rsplit("@", 1)[-1]
        if not host or host[0] in "<${%" or host.lower().startswith(LOCAL_HOSTS):
            continue
        yield "uri", m.group(0)
    for m in CRED_URI.finditer(line):
        if m.group(2)[0] in "<${%*":
            continue
        yield "uri", m.group(0)
    if PRIVATE_KEY.search(line):
        yield "secret", "private key header"
    for pat in SECRET_PATTERNS:
        for m in pat.finditer(line):
            yield "secret", m.group(0)
    for m in ASSIGN.finditer(line):
        val = m.group(1)
        if (any(c.isdigit() for c in val) and any(c.isalpha() for c in val)
                and _entropy(val) >= 3.5 and "example" not in val.lower()):
            yield "secret", m.group(0)
    for m in HOME_PATH.finditer(line):
        if m.group(1).lower() not in HOME_OK:
            yield "home_path", m.group(0)
    low = line.lower()
    for term in terms_lower:
        if term in low:
            yield "term", term


def _is_binary(path):
    try:
        with open(path, "rb") as fh:
            return b"\0" in fh.read(8192)
    except OSError:
        return True


def _walk(paths_in):
    for root in paths_in:
        if os.path.isfile(root):
            yield root
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            norm = os.path.normpath(dirpath)
            if any(norm.endswith(rel) or (rel + os.sep) in (norm + os.sep) for rel in SKIP_REL):
                dirnames[:] = []
                continue
            for name in filenames:
                yield os.path.join(dirpath, name)


def scan(paths_in, terms=None):
    """Return a list of {"file", "line", "kind", "match"} for every hit under paths_in."""
    terms_lower = [t.lower() for t in (terms or []) if t.strip()]
    hits = []
    for path in _walk(paths_in):
        if os.path.basename(path) == TERMS_FILE:
            continue
        try:
            if os.path.getsize(path) > MAX_BYTES or _is_binary(path):
                continue
            with open(path, encoding="utf-8", errors="replace") as fh:
                lines = fh.read().splitlines()
        except OSError:
            continue
        for no, line in enumerate(lines, 1):
            if ALLOW_MARK in line:
                continue
            seen = set()
            for kind, text in _scan_line(line, terms_lower):
                if (kind, text) in seen:
                    continue
                seen.add((kind, text))
                hits.append({"file": path, "line": no, "kind": kind, "match": text})
    return hits


def _mask(text):
    return text if len(text) <= 6 else text[:3] + "..." + str(len(text))


def run(argv):
    args = list(argv)
    as_json = "--json" in args
    args = [a for a in args if a != "--json"]
    terms_path = None
    if "--terms" in args:
        i = args.index("--terms")
        if i + 1 >= len(args):
            print("scrub: --terms needs a file", file=sys.stderr)
            return 2
        terms_path = args[i + 1]
        del args[i:i + 2]
    root = paths.repo_root()
    if terms_path is None:
        terms_path = os.path.join(paths.repo_dir(create=False), TERMS_FILE)
    targets = args or [root]
    hits = scan(targets, load_terms(terms_path))
    cwd = os.getcwd()
    for h in hits:
        try:
            rel = os.path.relpath(h["file"], cwd)
        except ValueError:                       # Windows: the file is on another drive
            rel = ".."
        h["file"] = rel if not rel.startswith("..") else h["file"]
        h["match"] = _mask(h["match"])
    if as_json:
        print(json.dumps(hits, indent=2))
    else:
        for h in hits:
            print(f"{h['file']}:{h['line']}:{h['kind']}")
        print(f"scrub: {len(hits)} hit(s)" if hits else "scrub: clean")
    return 1 if hits else 0
