"""Control Room sampler + safe task control (ALEX blueprint 12). Stdlib only; reads /proc and /sys, never writes them.
On macOS/Windows the process table and host numbers come from troupe.osal (ps / PowerShell CIM / ctypes); disk, net
and temperature read as zero/None there, and Windows offers stop/force_stop only (no pause/resume signals).

`snapshot()` -> host numbers + task groups; `classify(proc)` -> (group, actionable); `act(pid, start, action)` signals a
process only when it is allow-listed (own user + known group + not protected) and its start time still matches.
Tests point PROC_ROOT / SYS_ROOT at a fake tree.
"""
import fnmatch
import json
import os
import re
import shutil
import subprocess
import threading
import time

try:
    import pwd
except ImportError:             # not POSIX: the module still imports, snapshot is empty
    pwd = None

from troupe import osal, paths

PROC_ROOT = "/proc"
SYS_ROOT = "/sys"
HOME_ROOT = os.path.realpath(os.path.expanduser("~"))      # processes report their real folder
CURRENT_UID = osal.current_uid()        # POSIX uid; Windows: this logon session id
FACE_PID = os.getpid()
FORCE_AFTER = 10.0              # seconds a stop must be outstanding before force_stop is allowed
START_TOL = 0.005
CLK_TCK = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
PAGE = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096

# exact names or fnmatch patterns, compared lowercase against the process name and argv[0] basename
PROTECTED_NAMES = frozenset({
    "systemd", "systemd*", "init", "gdm*", "gnome-shell", "gnome-session*", "xorg", "xwayland", "mutter",
    "pipewire*", "wireplumber", "pulseaudio", "dbus*", "networkmanager", "wpa_supplicant", "forti*", "openvpn",
    "wireguard*", "wg", "wg-quick", "*vpn*", "s1-agent*", "sentinel*", "crowdstrike*", "falcon*", "clamd",
    "ssh-agent", "gpg-agent", "gnome-keyring*", "apt*", "dpkg*", "snapd", "dockerd", "containerd*",
    # macOS
    "kernel_task", "launchd", "windowserver", "loginwindow", "coreaudiod", "mds", "mds_stores", "mdworker*",
    "cfprefsd", "distnoted", "configd", "opendirectoryd", "securityd", "trustd", "syspolicyd", "powerd",
    "bluetoothd", "airportd", "usbd", "dock", "finder", "systemuiserver", "controlcenter", "logd", "notifyd",
    "hidd", "coreservicesd", "launchservicesd", "tccd", "fseventsd", "kextd", "kernelmanagerd", "sharingd",
    "symptomsd", "xprotect*", "endpointsecurity*", "softwareupdated", "installd", "diskarbitrationd", "watchdogd",
    "runningboardd", "usernoted", "universalaccessd", "locationd", "apsd", "nsurlsessiond", "com.apple.*",
    # Windows (names compared without .exe)
    "system", "idle", "system idle process", "registry", "memory compression", "secure system", "smss", "csrss",
    "wininit", "winlogon", "lsass", "lsaiso", "lsm", "services", "svchost", "explorer", "dwm", "fontdrvhost",
    "sihost", "ctfmon", "taskhostw", "runtimebroker", "audiodg", "spoolsv", "searchindexer", "searchhost",
    "startmenuexperiencehost", "shellexperiencehost", "textinputhost", "applicationframehost", "logonui",
    "userinit", "conhost", "dllhost", "wmiprvse", "wudfhost", "trustedinstaller", "tiworker", "msiexec",
    "securityhealth*", "msmpeng", "nissrv", "mpdefendercoreservice", "smartscreen", "*defender*", "*antimalware*",
})
# everything descends from these (Linux init, macOS launchd, the Windows shell, the VS Code main process)
ANCESTRY_EXEMPT = frozenset({"systemd", "systemd*", "init", "code", "launchd", "explorer", "electron", "system"})
ACTIONABLE_GROUPS = ("fastapi", "celery", "dev", "ai", "troupe", "editor_helper")
GROUPS = (("fastapi", "FastAPI / uvicorn"), ("celery", "Celery"), ("dev", "Dev servers & scripts"),
          ("ai", "AI workers"), ("troupe", "troupe / ALEX"), ("editor_helper", "Editor helpers"),
          ("system", "System (read-only)"))
ACTIONS = osal.process_actions()        # Windows: ("stop", "force_stop")
EDITOR_NAMES = ("cloudcode_cli", "pylance", "pyright*", "tsserver", "typescript-language*", "gopls", "rust-analyzer",
                "clangd", "jdtls", "*language-server*", "*languageserver*", "*-ls", "eslint*")
DEV_NAMES = {"node", "nodejs", "npm", "npx", "vite", "next", "next-server", "yarn", "pnpm", "bun", "deno", "tsx",
             "python", "python3", "ruby", "php"}
SCRIPT_NAMES = ("python", "python3", "node", "nodejs", "ruby", "php")
MAX_SYSTEM_ROWS = 80

_lock = threading.Lock()
_prev = {"t": 0.0, "cpu": {}, "proc": {}, "disk": None, "net": None}
_stop_requested = {}            # (pid, start) -> time of the stop request
_repo_cache = {}


# ---------- low-level readers ----------
def _read(*parts):
    try:
        with open(os.path.join(*parts), encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def _procfs():
    return osal.OS == "linux"


def _from_osal(p):
    """osal.list_processes() row -> the raw dict _read_proc builds from /proc."""
    argv = list(p.get("argv") or [])
    cwd = ""
    for a in argv[1:]:          # no cheap cwd off Linux: a script path under home stands in for it
        if os.path.isabs(a) and _under_home(a):
            cwd = os.path.dirname(a)
            break
    uid = p.get("uid", -1)
    user = p.get("user") or ""
    if not user:
        user = (os.environ.get("USERNAME") or os.environ.get("USER") or str(uid)) if uid == CURRENT_UID \
            else "session %s" % uid
    name = p.get("name") or "?"
    return {"pid": p["pid"], "ppid": int(p.get("ppid") or 0), "name": name, "argv": argv,
            "cmd": p.get("cmdline") or " ".join(argv) or "[%s]" % name, "uid": uid, "user": user,
            "start": float(p.get("start") or 0.0), "rss": int(p.get("rss_kb") or 0) * 1024,
            "ticks": int(round(float(p.get("cpu_time") or 0.0) * CLK_TCK)), "cwd": cwd}


def _read_proc(pid, fresh=False):
    """Raw facts for one pid from PROC_ROOT (or osal off Linux), or None when it vanished/unreadable."""
    if not _procfs():
        for p in osal.list_processes(max_age=0.0 if fresh else 2.0):
            if p["pid"] == int(pid):
                return _from_osal(p)
        return None
    base = os.path.join(PROC_ROOT, str(pid))
    stat = _read(base, "stat")
    if not stat or ")" not in stat or "(" not in stat:
        return None
    name = stat[stat.index("(") + 1:stat.rindex(")")]
    f = stat[stat.rindex(")") + 2:].split()
    try:
        ppid, ticks = int(f[1]), int(f[11]) + int(f[12])
        start, rss = int(f[19]) / CLK_TCK, int(f[21]) * PAGE
    except (IndexError, ValueError):
        return None
    uid = -1
    for line in _read(base, "status").splitlines():
        if line.startswith("Uid:"):
            try:
                uid = int(line.split()[1])
            except (IndexError, ValueError):
                pass
            break
    argv = [a for a in _read(base, "cmdline").split("\0") if a]
    cwd = ""
    try:
        cwd = os.readlink(os.path.join(base, "cwd"))
    except OSError:
        pass
    user = str(uid)
    if pwd:
        try:
            user = pwd.getpwuid(uid).pw_name
        except KeyError:
            pass
    return {"pid": pid, "ppid": ppid, "name": name, "argv": argv, "cmd": " ".join(argv) or "[%s]" % name,
            "uid": uid, "user": user, "start": start, "rss": rss, "ticks": ticks, "cwd": cwd}


def _pids():
    try:
        return [int(n) for n in os.listdir(PROC_ROOT) if n.isdigit()]
    except OSError:
        return []


def _chain(pid, table):
    """Ancestor [(pid, name)] nearest first; `table` caches raw reads (pid -> raw or None)."""
    out, seen, cur = [], {pid}, table.get(pid)
    if cur is None and pid not in table:
        cur = table[pid] = _read_proc(pid)
    while cur and cur["ppid"] > 0 and cur["ppid"] not in seen and len(out) < 64:
        ppid = cur["ppid"]
        seen.add(ppid)
        if ppid not in table:
            table[ppid] = _read_proc(ppid)
        parent = table[ppid]
        # Windows reuses a dead parent's pid: a "parent" that started after its child is someone else.
        if parent and not _procfs() and parent["start"] and cur["start"] and parent["start"] > cur["start"]:
            break
        cur = parent
        if cur:
            out.append((ppid, cur["name"]))
    return out


def _norm(name):
    n = str(name or "").lower()
    return n[:-4] if n.endswith(".exe") else n


def _names_of(proc):
    names = {_norm(proc.get("name"))}
    argv = proc.get("argv") or []
    if argv:
        names.add(_norm(os.path.basename(argv[0].replace("\\", "/"))))
    return {n for n in names if n}


def _name_match(names, patterns):
    return any(fnmatch.fnmatchcase(n, p) for n in names for p in patterns)


def _is_vscode_main(proc):
    return _name_match(_names_of(proc), ("code", "code-insiders", "codium", "electron")) and \
        not any(a.startswith("--type=") for a in (proc.get("argv") or []))


def _face_pids():
    """The Face server and its terminal/shell ancestors (by pid)."""
    pids = {FACE_PID}
    pids.update(p for p, _ in _chain(FACE_PID, {}))
    return pids


def _is_face_server(proc):
    cmd = proc.get("cmd") or ""
    return proc.get("pid") == FACE_PID or ("troupe" in cmd and " face" in cmd and "serve" in cmd)


def is_protected(proc, face_pids=None):
    pid = proc.get("pid")
    if pid == 1 or pid == FACE_PID or pid in (face_pids if face_pids is not None else _face_pids()):
        return True
    names = _names_of(proc)
    if _name_match(names, PROTECTED_NAMES) or _is_vscode_main(proc):
        return True
    for anc in proc.get("ancestors") or []:      # names of the parent chain
        low = _norm(anc)
        if _name_match({low}, ANCESTRY_EXEMPT):
            continue
        if _name_match({low}, PROTECTED_NAMES):
            return True
    return False


# ---------- classification ----------
def _under_home(cwd):
    root = HOME_ROOT.rstrip(os.sep)
    return bool(cwd) and cwd.startswith(root + os.sep) and cwd != root


def _group_of(proc):
    names, cmd = _names_of(proc), proc.get("cmd") or ""
    low = cmd.lower()
    argv_base = [os.path.basename(a).lower() for a in (proc.get("argv") or [])[:2]]
    if "troupe" in low and ("alex" in low or "face" in low or "troupe.face" in low):
        return "troupe"
    if "celery" in low and ("worker" in low or "beat" in low):
        return "celery"
    if _name_match(names, ("uvicorn", "gunicorn", "fastapi")) or re.search(r"\b(uvicorn|gunicorn)\b|fastapi (run|dev)", low):
        return "fastapi"
    if any(b in ("claude", "codex") for b in argv_base) or names & {"claude", "codex"} or \
            "claude-code" in low or "@openai/codex" in low or "ai" in (proc.get("ancestor_groups") or []):
        return "ai"
    if _name_match(names, EDITOR_NAMES) or any(_name_match({b}, ("*language-server*", "*languageserver*", "pyright*", "tsserver"))
                                               for b in argv_base):
        return "editor_helper"
    if "npm run" in low or "yarn run" in low or "pnpm run" in low:
        return "dev"
    if names & DEV_NAMES:
        if names & set(SCRIPT_NAMES):
            return "dev" if _under_home(proc.get("cwd") or "") else "system"
        return "dev"
    return "system"


def classify(proc):
    """(group_key, actionable). Actionable only for the current user, a known group, and nothing protected."""
    if is_protected(proc):
        return "system", False
    group = _group_of(proc)
    ok = (proc.get("uid") == CURRENT_UID and group in ACTIONABLE_GROUPS
          and not (group == "troupe" and _is_face_server(proc)))
    return group, ok


def _repo_of(cwd):
    if not cwd or not _under_home(cwd):
        return ""
    if cwd in _repo_cache:
        return _repo_cache[cwd]
    cur, repo = cwd, ""
    for _ in range(12):
        if os.path.exists(os.path.join(cur, ".git")):
            repo = os.path.basename(cur)
            break
        parent = os.path.dirname(cur)
        if parent == cur or not _under_home(parent):
            break
        cur = parent
    if not repo:
        rel = os.path.relpath(cwd, HOME_ROOT)
        repo = rel.split(os.sep)[0]
    if len(_repo_cache) > 500:
        _repo_cache.clear()
    _repo_cache[cwd] = repo
    return repo


def _is_ai_raw(raw):
    return bool(raw) and bool(_names_of(raw) & {"claude", "codex"} or any(
        os.path.basename(a).lower() in ("claude", "codex") for a in raw["argv"][:2]) or "claude-code" in raw["cmd"].lower())


def _enrich(raw, table, face_pids):
    chain = _chain(raw["pid"], table)
    proc = dict(raw, ancestors=[n for _, n in chain], ancestor_pids=[p for p, _ in chain])
    if any(_is_ai_raw(table.get(p)) for p, _ in chain):      # children of claude/codex are AI workers too
        proc["ancestor_groups"] = ["ai"]
    group, ok = classify(proc)
    proc["protected"] = is_protected(proc, face_pids)
    if proc["protected"]:
        group, ok = "system", False
    proc["group"], proc["actionable"] = group, ok
    return proc


# ---------- host numbers ----------
def _cpu_times():
    out = {}
    for line in _read(PROC_ROOT, "stat").splitlines():
        if line.startswith("cpu"):
            f = line.split()
            try:
                vals = [int(x) for x in f[1:9]]
            except ValueError:
                continue
            out[f[0]] = (sum(vals), vals[3] + vals[4])      # total, idle+iowait
    return out


def _cpu_pct(prev, cur):
    pct = {}
    for k, (tot, idle) in cur.items():
        ptot, pidle = prev.get(k, (0, 0))
        dt = tot - ptot
        pct[k] = round(100.0 * (dt - (idle - pidle)) / dt, 1) if dt > 0 else 0.0
    return pct


def _meminfo():
    m = {}
    for line in _read(PROC_ROOT, "meminfo").splitlines():
        parts = line.replace(":", "").split()
        if len(parts) >= 2 and parts[1].isdigit():
            m[parts[0]] = int(parts[1]) * 1024
    total, avail = m.get("MemTotal", 0), m.get("MemAvailable", m.get("MemFree", 0))
    st, sf = m.get("SwapTotal", 0), m.get("SwapFree", 0)
    return ({"total": total, "available": avail, "used": total - avail,
             "percent": round(100.0 * (total - avail) / total, 1) if total else 0.0},
            {"total": st, "used": st - sf, "percent": round(100.0 * (st - sf) / st, 1) if st else 0.0})


def _disk_bytes():
    rd = wr = 0
    for line in _read(PROC_ROOT, "diskstats").splitlines():
        f = line.split()
        if len(f) > 9 and re.match(r"^(sd[a-z]+|nvme\d+n\d+|vd[a-z]+|xvd[a-z]+|mmcblk\d+)$", f[2]):
            rd += int(f[5]) * 512
            wr += int(f[9]) * 512
    return rd, wr


def _net_bytes():
    rx = tx = 0
    for line in _read(PROC_ROOT, "net", "dev").splitlines()[2:]:
        if ":" not in line:
            continue
        iface, rest = line.split(":", 1)
        f = rest.split()
        if iface.strip() != "lo" and len(f) >= 9:
            rx += int(f[0])
            tx += int(f[8])
    return rx, tx


def _temp():
    best = None
    pats = (os.path.join(SYS_ROOT, "class", "thermal"), os.path.join(SYS_ROOT, "class", "hwmon"))
    for root in pats:
        try:
            entries = os.listdir(root)
        except OSError:
            continue
        for e in entries:
            d = os.path.join(root, e)
            try:
                files = [f for f in os.listdir(d) if f == "temp" or (f.startswith("temp") and f.endswith("_input"))]
            except OSError:
                continue
            for f in files:
                raw = _read(d, f).strip()
                try:
                    c = int(raw) / 1000.0
                except ValueError:
                    continue
                if 0 < c < 150 and (best is None or c > best):
                    best = c
    return round(best, 1) if best is not None else None


def _battery():
    root = os.path.join(SYS_ROOT, "class", "power_supply")
    try:
        entries = sorted(os.listdir(root))
    except OSError:
        return None
    for e in entries:
        d = os.path.join(root, e)
        if _read(d, "type").strip() == "Battery" or e.startswith("BAT"):
            cap = _read(d, "capacity").strip()
            if cap.isdigit():
                return {"percent": int(cap), "status": _read(d, "status").strip() or "Unknown"}
    return None


def _rate(prev, cur, dt):
    if prev is None or dt <= 0:
        return 0.0, 0.0
    return round(max(cur[0] - prev[0], 0) / dt, 1), round(max(cur[1] - prev[1], 0) / dt, 1)


# ---------- snapshot ----------
def _sample_all():
    if not _procfs():
        return {p["pid"]: _from_osal(p) for p in osal.list_processes()}
    table = {}
    for pid in _pids():
        table[pid] = _read_proc(pid)
    return table


def snapshot():
    with _lock:
        first = not _prev["t"]
        if first:                       # need two samples for a delta
            _prev.update(t=time.time(), cpu=_cpu_times(), disk=_disk_bytes(), net=_net_bytes(),
                         proc={p: (r["start"], r["ticks"]) for p, r in _sample_all().items() if r})
            time.sleep(0.2)
        now = time.time()
        dt = max(now - _prev["t"], 1e-3)
        cpu_now, disk_now, net_now = _cpu_times(), _disk_bytes(), _net_bytes()
        table = _sample_all()
        face = _face_pids()
        cores = _cpu_pct(_prev["cpu"], cpu_now)
        host_cpu = [cores[k] for k in sorted((k for k in cores if k != "cpu"), key=lambda k: int(k[3:]))]
        rbps, wbps = _rate(_prev["disk"], disk_now, dt)
        rxps, txps = _rate(_prev["net"], net_now, dt)
        up = _read(PROC_ROOT, "uptime").split() if _procfs() else []
        uptime_sys = float(up[0]) if up else (0.0 if _procfs() else now)    # off Linux, start is an epoch time
        by_group = {k: [] for k, _ in GROUPS}
        protected = 0
        new_proc = {}
        for pid, raw in table.items():
            if not raw:
                continue
            new_proc[pid] = (raw["start"], raw["ticks"])
            prev = _prev["proc"].get(pid)
            cpu = 0.0
            if prev and prev[0] == raw["start"]:
                cpu = round(100.0 * max(raw["ticks"] - prev[1], 0) / CLK_TCK / dt, 1)
            proc = _enrich(raw, table, face)
            if proc["protected"]:
                protected += 1
            own = raw["uid"] == CURRENT_UID
            by_group[proc["group"]].append({
                "pid": pid, "start": raw["start"], "name": raw["name"], "cmd": raw["cmd"][:300], "user": raw["user"],
                "ppid": raw["ppid"], "cpu": cpu, "rss": raw["rss"], "uptime": round(max(uptime_sys - raw["start"], 0), 1),
                "repo": _repo_of(raw["cwd"]) if own else "", "group": proc["group"],
                "protected": proc["protected"], "actions": list(osal.process_actions()) if proc["actionable"] else []})
        groups = []
        for key, label in GROUPS:
            tasks = sorted(by_group[key], key=lambda t: (-t["cpu"], -t["rss"]))
            groups.append({"key": key, "label": label, "count": len(tasks),
                           "tasks": tasks[:MAX_SYSTEM_ROWS] if key == "system" else tasks})
        if _procfs():
            load = [float(x) for x in _read(PROC_ROOT, "loadavg").split()[:3]] or [0.0, 0.0, 0.0]
            ram, swap = _meminfo()
            battery = _battery()
        else:
            load, battery = osal.load_average(), osal.battery()
            mem = osal.memory() or {"total": 0, "available": 0}
            total, avail = mem["total"], mem["available"]
            ram = {"total": total, "available": avail, "used": total - avail,
                   "percent": round(100.0 * (total - avail) / total, 1) if total else 0.0}
            swap = {"total": 0, "used": 0, "percent": 0.0}
            busy = sum(t["cpu"] for g in by_group.values() for t in g)      # no /proc/stat: sum of tasks
            cores["cpu"] = round(min(100.0, busy / max(os.cpu_count() or 1, 1)), 1)
        _prev.update(t=now, cpu=cpu_now, disk=disk_now, net=net_now, proc=new_proc)
        return {"host": {"cpu_per_core": host_cpu, "cpu_total": cores.get("cpu", 0.0), "load": load, "ram": ram,
                         "swap": swap, "disk_io": {"read_bytes": disk_now[0], "write_bytes": disk_now[1],
                                                   "read_bps": rbps, "write_bps": wbps},
                         "temp": _temp(), "battery": battery,
                         "net": {"rx_bytes": net_now[0], "tx_bytes": net_now[1], "rx_bps": rxps, "tx_bps": txps},
                         "ts": now},
                "groups": groups, "protected_count": protected}


# ---------- actions ----------
def log_path():
    d = os.path.join(paths.troupe_home(), "alex")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "actions.log")


def _log(who, pid, name, action, result):
    row = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "who": who, "pid": pid, "name": name, "action": action,
           "result": result}
    try:
        with open(log_path(), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _bg_session_id(proc):
    """A background Claude session id on the command line (--session-id / --resume <uuid> with --bg), else ''."""
    argv = proc.get("argv") or []
    if not any(a in ("--bg", "--background", "daemon") for a in argv):
        return ""
    for i, a in enumerate(argv[:-1]):
        if a in ("--session-id", "--resume", "-r") and re.match(r"^[0-9a-fA-F-]{8,}$", argv[i + 1]):
            return argv[i + 1]
    return ""


def act(pid, start, action, who="face"):
    """Signal one allow-listed process. Re-reads it and refuses on any mismatch. -> {"ok", "reason"}."""
    def done(ok, reason, name=""):
        _log(who, pid, name, action, ("ok: " if ok else "refused: ") + reason)
        return {"ok": ok, "reason": reason}

    if action not in osal.process_actions():
        return done(False, "%s is not available on this OS" % action if action in ACTIONS + ("pause", "resume")
                    else "unknown action")
    try:
        pid = int(pid)
        start = float(start)
    except (TypeError, ValueError):
        return done(False, "pid and start are required")
    table = {}
    raw = _read_proc(pid, fresh=True)
    if raw is None:
        return done(False, "process is gone")
    table[pid] = raw
    if abs(raw["start"] - start) > START_TOL:
        return done(False, "start time changed (pid reused)", raw["name"])
    proc = _enrich(raw, table, _face_pids())
    if not proc["actionable"]:
        why = "protected" if proc["protected"] else ("not your process" if raw["uid"] != CURRENT_UID else "not in an allowed group")
        return done(False, why, raw["name"])
    key = (pid, raw["start"])
    if action == "force_stop":
        asked = _stop_requested.get(key)
        if asked is None or time.time() - asked < FORCE_AFTER:
            return done(False, "force stop needs a stop requested at least %d s earlier" % FORCE_AFTER, raw["name"])
    try:
        if action == "stop" and proc["group"] == "ai" and _bg_session_id(proc) and shutil.which("claude"):
            sid = _bg_session_id(proc)
            out = subprocess.run([*osal.program(shutil.which("claude")), "stop", sid], capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=30)
            if out.returncode != 0:
                return done(False, "claude stop failed: " + (out.stderr or out.stdout).strip()[:120], raw["name"])
            _stop_requested[key] = time.time()
            return done(True, "claude stop " + sid, raw["name"])
        again = _read_proc(pid, fresh=True)           # last re-check right before the signal
        if again is None or abs(again["start"] - start) > START_TOL:
            return done(False, "process changed before signal", raw["name"])
        sent = osal.signal_process(pid, action)       # SIGSTOP/SIGCONT/SIGTERM/SIGKILL; Windows: close/terminate
    except ProcessLookupError:
        return done(False, "process is gone", raw["name"])
    except PermissionError:
        return done(False, "permission denied", raw["name"])
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return done(False, "failed: %s" % exc, raw["name"])
    if action == "stop":
        _stop_requested[key] = time.time()
    return done(True, "sent " + sent, raw["name"])
