#!/usr/bin/python3 -I
"""Unreal gate: one shared queue for every Unreal Engine run that coding agents start on this Mac.

  gate.py status                 what is running, what is waiting, how much room there is
  gate.py run [--] cmd ...       run a command through the gate by hand
  gate.py check 'command'        say whether the hook would send this command through the gate
  gate.py hook claude|codex      the agent calls this before every shell command (install.py sets it up)
  gate.py inside                 for scripts: exit code 0 when this command already has its place
  gate.py acquire / watch        used by enter.sh and by the gate itself, not by people

A run starts when it is its turn and there is room. The gate never closes a program. If memory or disk is nearly gone
it pauses the newest run that came through it, and lets it go on when there is room again. README.md says more.
"""

import fcntl
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # python3 -I leaves it out
import detect  # noqa: E402
from machine import CFG, CODE, HEAVY_PROC, HOME, STATE, TESTING, alive, family, is_unreal, machine, processes, usage  # noqa: E402


# ---------------------------------------------------------------- tickets
class Lock:
    def __enter__(self):
        os.makedirs(os.path.join(STATE, "tickets"), exist_ok=True)
        self.f = open(os.path.join(STATE, "lock"), "w")
        fcntl.flock(self.f, fcntl.LOCK_EX)

    def __exit__(self, *a):
        self.f.close()


def tpath(tid):
    return os.path.join(STATE, "tickets", tid + ".json")


def save(t):
    tmp = tpath(t["id"]) + ".tmp%d" % os.getpid()
    with open(tmp, "w") as f:
        json.dump(t, f)
    os.replace(tmp, tpath(t["id"]))


def load(tid):
    try:
        with open(tpath(tid)) as f:
            return json.load(f)
    except Exception:
        return None


def drop(tid):
    try:
        os.unlink(tpath(tid))
    except FileNotFoundError:
        pass


def log(msg):
    try:
        p = os.path.join(STATE, "gate.log")
        if os.path.exists(p) and os.path.getsize(p) > 2000000:
            os.replace(p, p + ".old")
        with open(p, "a") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except Exception:
        pass


def members_alive(t):
    return [m for m in t.get("members", []) if alive(m[0], m[1])]


def ticket_lives(t):
    if t["state"] == "waiting":
        return alive(t["waiter"][0], t["waiter"][1]) and alive(t["pid"], t["start"])
    return alive(t["pid"], t["start"]) or bool(members_alive(t))


def tickets():
    """all living tickets; what a crash left behind is cleared here (call with the lock held)"""
    out = []
    d = os.path.join(STATE, "tickets")
    for n in sorted(os.listdir(d)):
        if not n.endswith(".json"):
            continue
        t = load(n[:-5])
        if t is None:
            continue
        if ticket_lives(t):
            out.append(t)
        else:
            log("cleared %s (%s), its command is gone" % (t["id"], t["label"]))
            drop(t["id"])
    return out


def footprint(t, procs):
    pids = family(t["pid"], procs) if alive(t["pid"], t["start"]) else set()
    pids |= {m[0] for m in members_alive(t)}
    return sum((usage(p) or (0,))[0] for p in pids), pids


def history():
    try:
        with open(os.path.join(STATE, "history.json")) as f:
            return json.load(f)
    except Exception:
        return {}


def need_for(key, kind):
    peaks = history().get(key)
    base = CFG["need_gb"].get(kind, 9.5)
    if not peaks:
        return base
    return round(max(2, max(peaks) * 1.15), 1)


def turn_order(ts):
    """who goes next: a session with nothing running before one that already has a run, then first come first served"""
    busy = {}
    for t in ts:
        if t["state"] == "active":
            busy[t["session"]] = busy.get(t["session"], 0) + 1
    return sorted((t for t in ts if t["state"] == "waiting"), key=lambda t: (busy.get(t["session"], 0), t["created"]))


def look(ts, folder=None):
    """everything an admission depends on"""
    procs = processes()
    m = machine(folder)
    mine = set()
    pending = 0.0
    act = [t for t in ts if t["state"] == "active"]
    for t in act:
        t["now"], pids = footprint(t, procs)
        mine |= pids
        pending += max(0.0, t["need"] - t["now"])
    guests = []
    for pid, (_, _, cmd) in procs.items():
        if pid not in mine and is_unreal(cmd):
            u = usage(pid)
            if u:
                guests.append((pid, u[0], cmd))
                pending += max(0.0, CFG["need_gb"]["game"] - u[0]) if u[0] < 6 else 0
    m["avail"] = m["level"] / 100 * m["total"]
    m["pending"] = pending
    return m, act, guests


def room(need, m, act, guests):
    """(yes/no, why not, is it the disk)"""
    n = len(act) + len(guests)
    floor = CFG["disk_floor_gb"] + CFG["disk_each_gb"] * n
    if m["disk"] < floor:
        return (
            False,
            "only %.0f GB of disk is free, %.0f GB is needed" % (m["disk"], floor),
            m["disk"] < CFG["disk_floor_gb"],
        )
    if n == 0:
        if m["level"] >= CFG["alone_level"]:
            return True, "", False
        return False, "only %d%% of memory is free" % m["level"], False
    if m["swap"] > CFG["swap_busy_gb"]:
        return (
            False,
            "%.0f GB of memory has already moved to the disk, so no second run until that one ends" % m["swap"],
            False,
        )
    left = m["avail"] - m["pending"] - need
    if left < CFG["margin_gb"]:
        return (
            False,
            "it needs about %.0f GB of memory and %.0f GB can be used safely"
            % (need, max(0, m["avail"] - m["pending"] - CFG["margin_gb"])),
            False,
        )
    return True, "", False


def place_of(pid):
    """the place that this process, or one above it, already has"""
    procs = processes()
    with Lock():
        held = {t["pid"]: t for t in tickets() if t["state"] == "active"}
    while pid > 1:
        if pid in held:
            return held[pid]
        pid = procs.get(pid, (0,))[0]
    return None


def names(ts):
    return ", ".join("%s (%s)" % (t["label"], t["kind"]) for t in ts)


def acquire(pid, kind, label, key, session, say=True):
    u = usage(pid)
    w = usage(os.getpid())
    if u is None:
        return None
    t = {
        "id": uuid.uuid4().hex[:8],
        "state": "waiting",
        "pid": pid,
        "start": u[1],
        "waiter": [os.getpid(), w[1]],
        "kind": kind,
        "label": label,
        "key": key,
        "session": session,
        "dir": os.getcwd(),
        "created": time.time(),
        "need": need_for(key, kind),
        "members": [],
        "peak": 0,
    }

    def out(s):
        if say:
            print("Unreal gate: " + s, file=sys.stderr, flush=True)

    def bye(*a):
        drop(t["id"])
        os._exit(130)

    for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(s, bye)
    with Lock():
        save(t)
    told, disk_since = 0.0, None
    try:
        while True:
            if not alive(pid, t["start"]):
                drop(t["id"])
                return None  # the command itself is gone
            with Lock():
                if load(t["id"]) is None:
                    save(t)
                ts = tickets()
                m, act, guests = look(ts, t["dir"])
                order = turn_order(ts)
                ahead = []
                for x in order:
                    if x["id"] == t["id"]:
                        break
                    ahead.append(x)
                ok, why, is_disk = room(t["need"], m, act, guests)
                if ok and not ahead:
                    t["state"] = "active"
                    t["admitted"] = time.time()
                    save(t)
                    waited = t["admitted"] - t["created"]
                    log(
                        "start %s %s [%s] need %.1f GB, waited %.0f s, free %d%%, disk %.0f, swap %.0f, others %d+%d"
                        % (
                            t["id"],
                            label,
                            kind,
                            t["need"],
                            waited,
                            m["level"],
                            m["disk"],
                            m["swap"],
                            len(act),
                            len(guests),
                        )
                    )
                    out(
                        "go. %s, about %.0f GB. %s%s"
                        % (
                            label,
                            t["need"],
                            "Waited %d s. " % waited if waited > 5 else "",
                            "Also running: " + names(act)
                            if act
                            else "Nothing else is running."
                            if not guests
                            else "Another Unreal is open.",
                        )
                    )
                    return t
            now = time.time()
            disk_since = (disk_since or now) if is_disk else None
            limit = CFG["max_wait_disk_min"] * 60 if is_disk else CFG["max_wait_min"] * 60
            if now - (disk_since if is_disk else t["created"]) > limit:
                drop(t["id"])
                log("gave up %s %s: %s" % (t["id"], label, why))
                why = why or "others were ahead the whole time"
                out(
                    "NOT STARTED. "
                    + why[:1].upper()
                    + why[1:]
                    + ". Nothing was run. Tell the user"
                    + (", and ask what can be deleted." if is_disk else ". Do not go around the gate.")
                )
                return None
            if now - told > 60:
                reason = ("%d ahead: %s" % (len(ahead), names(ahead))) if ahead and ok else why or "others are ahead"
                out(
                    "waiting. %s.%s It starts by itself when there is room."
                    % (
                        reason[:1].upper() + reason[1:],
                        " Running: " + names(act) + "." if act else " Another Unreal is open." if guests else "",
                    )
                )
                told = now
            time.sleep(0.5 if TESTING else 3)
    except BaseException:
        drop(t["id"])
        raise


# ---------------------------------------------------------------- one small watcher per run
def notify(text):
    if TESTING:
        return
    subprocess.run(
        ["/usr/bin/osascript", "-e", 'display notification %s with title "Unreal gate"' % json.dumps(text)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def watch(tid):
    t = load(tid)
    paused = []
    nap = 0.3 if TESTING else 2
    saved = 0
    low = 0

    def go_on():
        for p, s in paused:
            if alive(p, s):
                try:
                    os.kill(p, signal.SIGCONT)
                except OSError:
                    pass
        paused.clear()

    try:
        while t:
            procs = processes()
            shell = alive(t["pid"], t["start"])
            known = {m[0]: m[1] for m in t["members"]}
            fam = family(t["pid"], procs, True) - ({t["pid"]} if not shell else set())
            for p in list(known):
                fam |= family(p, procs) if alive(p, known[p]) else set()
            for p in fam:
                if (
                    p in procs
                    and p not in known
                    and HEAVY_PROC.search(procs[p][2])
                    and not re.match(r"^\S*/(z|ba)?sh ", procs[p][2])
                ):
                    u = usage(p)
                    if u:
                        known[p] = u[1]
            t["members"] = [[p, s] for p, s in known.items() if alive(p, s)]
            now = sum((usage(p) or (0,))[0] for p in fam)
            t["peak"] = max(t["peak"], now)
            if not shell and not t["members"]:
                break
            if not shell:
                fam = {m[0] for m in t["members"]}
            if time.time() - saved > (0 if TESTING else 4):
                if load(tid) is None:
                    return
                save(t)
                saved = time.time()
            m = machine(t["dir"])
            if paused:
                if m["disk"] >= CFG["resume_disk_gb"] and m["level"] >= CFG["resume_level"]:
                    go_on()
                    log("resumed %s %s" % (tid, t["label"]))
                    notify("%s goes on: there is room again." % t["label"])
            elif m["disk"] < CFG["pause_disk_gb"] or m["level"] < CFG["pause_level"]:
                low += 1
                with Lock():
                    act = [x for x in tickets() if x["state"] == "active"]
                if low >= 2 and act and max(act, key=lambda x: x["admitted"])["id"] == tid:
                    for p, s in t["members"]:
                        if p in procs and is_unreal(procs[p][2]):
                            try:
                                os.kill(p, signal.SIGSTOP)
                                paused.append((p, s))
                            except OSError:
                                pass
                    if paused:
                        log("PAUSED %s %s: free %d%%, disk %.0f GB" % (tid, t["label"], m["level"], m["disk"]))
                        notify(
                            "%s is paused: %d%% memory and %.0f GB disk free. Free some space and it goes on."
                            % (t["label"], m["level"], m["disk"])
                        )
            else:
                low = 0
            time.sleep(nap)
        with Lock():
            if t["peak"] > 0.3:
                h = history()
                h[t["key"]] = (h.get(t["key"], []) + [round(t["peak"], 2)])[-5:]
                tmp = os.path.join(STATE, "history.json.tmp")
                with open(tmp, "w") as f:
                    json.dump(h, f, indent=1)
                os.replace(tmp, os.path.join(STATE, "history.json"))
            drop(tid)
        log(
            "end %s %s, most memory used %.1f GB, ran %.0f s"
            % (tid, t["label"], t["peak"], time.time() - t["admitted"])
        )
    finally:
        go_on()


def start_watch(tid):
    subprocess.Popen(
        ["/usr/bin/python3", "-I", os.path.abspath(__file__), "watch", tid],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=open(os.path.join(STATE, "watch-errors.log"), "a"),
        start_new_session=True,
        close_fds=True,
    )


def enter(pid, kind, label, key, session):
    """0: go on, 75: nothing may be started"""
    if place_of(pid):
        return 0
    t = acquire(pid, kind, label, key, session)
    if not t:
        return 75
    start_watch(t["id"])
    return 0


def in_sandbox():
    """Codex, and Claude Code if you turn it on, can run a command in a macOS sandbox. It hides memory and processes."""
    try:
        processes()
        with Lock():
            return False
    except PermissionError:
        return True
    except OSError:
        return False


def enter_line(run, session):
    """the line that goes in front of the command: a plain command, so the agents' own permission rules can deal with it"""
    return " ".join([shlex.quote(os.path.join(CODE, "enter.sh")), run["kind"], run["label"], run["key"], session])


def hook(agent):
    """Claude Code and Codex call this before every shell command, and run the command that it gives back"""
    d = json.load(sys.stdin)
    ti = d.get("tool_input") or {}
    c = ti.get("command")
    if not isinstance(c, str) or c.startswith(shlex.quote(os.path.join(CODE, "enter.sh")) + " "):
        return
    if not (detect.ANY.search(c) or re.search(r"/|\.(sh|zsh|bash|command|py|mjs|cjs|js|app|uproject)\b", c)):
        return
    run = detect.classify(c, d.get("cwd") or os.getcwd())
    if not run:
        return
    session = agent + "-" + re.sub(r"\W", "", d.get("session_id") or "none")[-8:]
    out = {"hookEventName": "PreToolUse", "updatedInput": dict(ti, command=enter_line(run, session) + "\n" + c)}
    if agent == "codex":
        out["permissionDecision"] = (
            "allow"  # Codex wants this with a changed command. It still asks for approval as before.
        )
    print(json.dumps({"hookSpecificOutput": out}))


def status():
    with Lock():
        ts = tickets()
        m, act, guests = look(ts)
    print("Memory %d%% free, %.1f GB moved to disk, disk %.0f GB free" % (m["level"], m["swap"], m["disk"]))
    for t in act:
        print(
            "RUNNING  %-34s %-8s session %s  %4.1f GB now, %4.1f GB kept for it, %d min"
            % (t["label"], t["kind"], t["session"], t["now"], t["need"], (time.time() - t["admitted"]) / 60)
        )
    for g in guests:
        print("OUTSIDE  pid %d, %.1f GB: an Unreal that did not come through the gate" % (g[0], g[1]))
    for t in turn_order(ts):
        ok, why, _ = room(t["need"], m, act, guests)
        print(
            "WAITING  %-34s %-8s session %s  %d min%s"
            % (t["label"], t["kind"], t["session"], (time.time() - t["created"]) / 60, "" if ok else ": " + why)
        )
    if not ts and not guests:
        print("Nothing is running or waiting.")


def main():
    a = sys.argv[1:]
    cmd = a[0] if a else "status"
    if cmd == "hook":
        try:
            hook(a[1] if len(a) > 1 else "claude")
        except Exception as e:  # a fault here must never stop a session from working
            os.makedirs(STATE, exist_ok=True)
            log("hook error: %r" % e)
        return 0
    if cmd == "status":
        if in_sandbox():
            print("The gate can't see memory and processes from inside a sandbox. Run this outside it.")
            return 1
        status()
        return 0
    if cmd == "check":
        r = detect.classify(a[1], a[2] if len(a) > 2 else os.getcwd())
        print(json.dumps(r) if r else "not Unreal")
        return 0
    if cmd == "inside":
        return 0 if place_of(os.getppid()) else 1
    if cmd == "watch":
        watch(a[1])
        return 0
    if cmd == "acquire":
        if in_sandbox():
            print(
                "Unreal gate: NOT STARTED. This command runs in a sandbox. Unreal Editor can't start there, and the gate can't see "
                "how much memory is free. Run the same command outside the sandbox; ask the user for permission if you need it.",
                file=sys.stderr,
            )
            return 75
        return enter(int(a[1]), *a[2:6])
    if cmd == "run":
        c = a[2:] if a[1:2] == ["--"] else a[1:]
        if not c:
            print(__doc__)
            return 2
        r = detect.classify(" ".join("'" + x.replace("'", "'\\''") + "'" for x in c), os.getcwd()) or {
            "kind": "game",
            "label": os.path.basename(c[0]),
            "key": "run/" + os.path.basename(c[0]),
        }
        code = enter(os.getpid(), r["kind"], r["label"], r["key"], "by-hand")
        if code:
            return code
        os.execvp(c[0], c)
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
