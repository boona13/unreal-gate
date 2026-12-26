#!/usr/bin/python3 -I
"""The queue and the detector, tested with stand-in programs and made-up memory and disk. Starts no Unreal.

python3 tests/test_gate.py [name ...]
"""

import json, os, re, shutil, signal, subprocess, sys, tempfile, threading, time

GATE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = tempfile.mkdtemp(prefix="uegate-")
results = {}


class T:
    def __init__(self, name, **machine):
        self.name = name
        self.dir = os.path.join(ROOT, name)
        os.makedirs(self.dir)
        self.ps = []
        self.set(**dict({"level": 90, "swap": 0, "disk": 200, "total": 51.5}, **machine))

    def set(self, **m):
        self.m = dict(getattr(self, "m", {}), **m)
        p = self.dir + "/fake.json"
        with open(p + ".t", "w") as f:
            json.dump(self.m, f)
        os.replace(p + ".t", p)

    def cfg(self, **c):
        json.dump(c, open(self.dir + "/config.json", "w"))

    def unreal(self, sec):
        return "/usr/bin/python3 -Ic 'import time; time.sleep(%s)' FAKE-UNREAL-%s" % (sec, self.name)

    def run(self, body, session="s1", kind="game", label="P/x", sh="/bin/zsh"):
        env = dict(os.environ, UE_GATE_DIR=self.dir)
        cmd = '"%s/enter.sh" %s %s %s/%s %s\n%s' % (GATE, kind, label, label, kind, session, body)
        out = open(self.dir + "/out%d" % len(self.ps), "w+")
        p = subprocess.Popen([sh, "-c", cmd], env=env, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
        p.out = out
        self.ps.append(p)
        return p

    def text(self, p):
        return open(p.out.name).read()

    def tickets(self, state=None):
        d = self.dir + "/tickets"
        r = []
        for n in os.listdir(d) if os.path.isdir(d) else []:
            if n.endswith(".json"):
                try:
                    r.append(json.load(open(d + "/" + n)))
                except Exception:
                    pass
        return [t for t in r if state in (None, t["state"])]

    def until(self, f, sec=12):
        e = time.time() + sec
        while time.time() < e:
            if f():
                return True
            time.sleep(0.05)
        return False

    def fakes(self):
        o = subprocess.run(["/bin/ps", "-axo", "pid=,stat=,command="], stdout=subprocess.PIPE).stdout.decode(
            "utf8", "replace"
        )
        return [
            (int(l.split()[0]), l.split()[1])
            for l in o.split("\n")
            if "FAKE-UNREAL-" + self.name in l and "zsh -c" not in l and "bash -c" not in l
        ]

    def end(self):
        for p in self.ps:
            try:
                os.killpg(p.pid, signal.SIGCONT)
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass


def t_together(t):
    a = [t.run(t.unreal(4), "s%d" % i) for i in range(3)]
    assert t.until(lambda: len(t.fakes()) == 3), "three did not run side by side though there was room"


def t_waits(t):
    t.set(level=45)
    a = t.run(t.unreal(3), "s1")
    assert t.until(lambda: len(t.fakes()) == 1)
    b = t.run(t.unreal(1), "s2")
    time.sleep(1.5)
    assert len(t.fakes()) == 1, "second one did not wait"
    assert "waiting. It needs about 10" in t.text(b), t.text(b)
    a.wait()
    assert b.wait(15) == 0
    assert "go. " in t.text(b)
    assert t.until(lambda: not t.tickets()), "places not given back"


def t_disk(t):
    t.cfg(max_wait_disk_min=0.03)
    t.set(disk=20)
    a = t.run("echo RAN")
    assert a.wait(15) == -signal.SIGTERM
    assert "NOT STARTED" in t.text(a) and "RAN" not in t.text(a)
    assert not t.tickets()


def t_disk_back(t):
    t.set(disk=20)
    a = t.run("echo RAN")
    time.sleep(1)
    assert "RAN" not in t.text(a)
    t.set(disk=200)
    assert a.wait(10) == 0 and "RAN" in t.text(a)


def t_swap(t):
    t.set(swap=30)
    a = t.run(t.unreal(3))
    assert t.until(lambda: len(t.fakes()) == 1)
    b = t.run("echo RAN", "s2")
    time.sleep(1.2)
    assert "RAN" not in t.text(b)
    assert b.wait(15) == 0


def t_crash(t):
    t.set(level=45)
    a = t.run(t.unreal(60))
    assert t.until(lambda: len(t.fakes()) == 1)
    b = t.run("echo RAN", "s2")
    time.sleep(1)
    assert "RAN" not in t.text(b)
    os.killpg(a.pid, signal.SIGKILL)
    assert b.wait(10) == 0, "a crashed run kept its place"


def t_waiter_killed(t):
    t.set(level=45)
    a = t.run(t.unreal(3))
    assert t.until(lambda: len(t.fakes()) == 1)
    b = t.run("echo B", "s2")
    assert t.until(lambda: t.tickets("waiting"))
    os.killpg(b.pid, signal.SIGKILL)
    c = t.run("echo C", "s3")
    assert c.wait(15) == 0, "a dead one in the queue blocked the next"


def t_left_behind(t):
    t.set(level=45)
    a = t.run("(nohup %s >/dev/null 2>&1 &); echo started" % t.unreal(4))
    assert a.wait(10) == 0
    time.sleep(0.8)
    assert len(t.fakes()) == 1
    b = t.run("echo RAN", "s2")
    time.sleep(1)
    assert "RAN" not in t.text(b), "Unreal left running was forgotten"
    assert b.wait(15) == 0


def t_fair(t):
    t.set(level=45)
    a = t.run(t.unreal(7), "s1")
    assert t.until(lambda: len(t.fakes()) == 1)
    a2 = t.run("echo A2; date +%s%N; sleep 1", "s1", label="P/second")
    assert t.until(lambda: len(t.tickets("waiting")) == 1)
    time.sleep(0.2)
    b = t.run("sleep 1", "s2")
    assert t.until(lambda: len(t.tickets("waiting")) == 2)
    a3 = None
    order = [x["session"] for x in sorted(t.tickets("waiting"), key=lambda x: x["created"])]
    assert order == ["s1", "s2"]
    assert t.until(lambda: "go. " in t.text(b) or "go. " in t.text(a2), 25)
    assert a2.wait(20) == 0 and b.wait(20) == 0
    log = open(t.dir + "/gate.log").read()
    st = [l for l in log.split("\n") if " start " in l]
    assert len(st) == 3


def t_fair_other_first(t):
    t.set(level=62)
    a = t.run(t.unreal(8), "s1", label="P/one")
    assert t.until(lambda: len(t.fakes()) == 1)
    g = t.run(t.unreal(3), "s3", label="G/one")
    assert t.until(lambda: len(t.fakes()) == 2)
    a2 = t.run("echo A2", "s1", label="P/second")
    assert t.until(lambda: len(t.tickets("waiting")) == 1)
    b = t.run("echo B; sleep 1", "s2", label="B/one")
    assert t.until(lambda: len(t.tickets("waiting")) == 2)
    assert b.wait(20) == 0 and a2.wait(20) == 0
    st = [l.split(" ")[4] for l in open(t.dir + "/gate.log").read().split("\n") if " start " in l]
    assert st.index("B/one") < st.index("P/second"), "one session took two places while another had none: %s" % st


def t_pause(t):
    a = t.run(t.unreal(9), "s1")
    assert t.until(lambda: len(t.fakes()) == 1)
    old = t.fakes()[0][0]
    time.sleep(0.5)
    b = t.run(t.unreal(5), "s2")
    assert t.until(lambda: len(t.fakes()) == 2)
    time.sleep(0.8)
    t.set(level=5)
    assert t.until(lambda: any("T" in s for _, s in t.fakes())), "nothing was paused"
    time.sleep(0.8)
    st = dict(t.fakes())
    assert "T" not in st[old], "the older run was paused"
    assert sum("T" in s for s in st.values()) == 1
    t.set(level=60)
    assert t.until(lambda: not any("T" in s for _, s in t.fakes())), "did not go on again"
    assert b.wait(20) == 0


def t_nested(t):
    t.set(level=45)
    a = t.run(
        '/bin/zsh -c \'"%s/enter.sh" game P/in P/in/game s1; "%s/gate.py" inside && echo INNER\'' % (GATE, GATE)
    )
    assert a.wait(10) == 0
    assert "INNER" in t.text(a) and t.text(a).count("go. ") == 1


def t_not_inside(t):
    a = t.run("(sleep 3; true)")
    assert t.until(lambda: t.tickets("active"))
    p = subprocess.run([GATE + "/gate.py", "inside"], env=dict(os.environ, UE_GATE_DIR=t.dir))
    assert p.returncode == 1 and a.wait(10) == 0


def t_by_hand(t):
    p = subprocess.run(
        [GATE + "/gate.py", "run", "--", "/bin/sh", "-c", "echo RAN $0; exit 3", "x y"],
        env=dict(os.environ, UE_GATE_DIR=t.dir),
        stdout=subprocess.PIPE,
    )
    assert p.returncode == 3 and p.stdout == b"RAN x y\n", p
    assert t.until(lambda: not t.tickets())


def t_outside(t):
    t.set(level=45)
    g = subprocess.Popen(["/usr/bin/python3", "-Ic", "import time; time.sleep(3)", "FAKE-UNREAL-" + t.name])
    time.sleep(0.4)
    a = t.run("echo RAN")
    time.sleep(1)
    assert "RAN" not in t.text(a), "an Unreal from outside was not counted"
    g.wait()
    assert a.wait(10) == 0


def t_race(t):
    t.set(level=62)
    a = [t.run(t.unreal(0.7), "s%d" % (i % 4)) for i in range(12)]
    most = 0
    while any(p.poll() is None for p in a):
        most = max(most, len(t.tickets("active")))
        time.sleep(0.03)
        assert time.time() - T0 < 60, "stuck"
    assert all(p.returncode == 0 for p in a)
    assert most == 2, "at most two should run, %d did" % most


def t_exit(t):
    for sh in ("/bin/zsh", "/bin/bash"):
        a = t.run("echo out; exit 7", sh=sh)
        assert a.wait(10) == 7 and "out" in t.text(a)


def t_learn(t):
    a = t.run(
        "/usr/bin/python3 -Ic 'import time; x=bytearray(700000000); time.sleep(2)' FAKE-UNREAL-%s" % t.name,
        label="P/big",
    )
    assert a.wait(15) == 0
    assert t.until(lambda: os.path.exists(t.dir + "/history.json"))
    h = json.load(open(t.dir + "/history.json"))["P/big/game"]
    assert 0.6 < h[-1] < 1.2, h


def t_faulty(t):
    os.makedirs(t.dir + "/lock")
    a = t.run("echo RAN")
    assert a.wait(10) == 0
    assert "NOT checked" in t.text(a) and "RAN" in t.text(a)


def t_hook(t):
    d = t.dir + "/Game/Tools"
    os.makedirs(d)
    open(t.dir + "/Game/Game.uproject", "w").write("{}")
    open(d + "/run.sh", "w").write(
        '#!/bin/zsh\nlow=(nice -n 12)\n$low "/Users/Shared/Epic Games/UE_5.5/Engine/Binaries/Mac/UnrealEditor" "$p/Game.uproject" -game &\n'
    )
    open(d + "/night.sh", "w").write('#!/bin/zsh\nhere=${0:A:h}\nfor i in 1 2; do "$here/run.sh" $i; done\n')
    open(d + "/look.sh", "w").write('ps ax | grep "Mac/UnrealEditor"\n')

    def h(c, cwd=t.dir + "/Game", agent="claude"):
        o = subprocess.run(
            ["/usr/bin/python3", "-I", GATE + "/gate.py", "hook", agent],
            input=json.dumps(
                {"session_id": "s", "cwd": cwd, "tool_name": "Bash", "tool_input": {"command": c, "timeout": 5}}
            ).encode(),
            stdout=subprocess.PIPE,
        ).stdout
        if not o:
            return None
        u = json.loads(o)["hookSpecificOutput"]
        assert (
            u.get("permissionDecision") == ("allow" if agent == "codex" else None)
            and u["updatedInput"]["timeout"] == 5
            and u["updatedInput"]["command"].endswith("\n" + c)
        )
        return re.search(r"enter\.sh['\"]? (\w+)", u["updatedInput"]["command"]).group(1)

    UE = '"/Users/Shared/Epic Games/UE_5.5/Engine/'
    for c, want in [
        ("Tools/run.sh a", "game"),
        ("Tools/night.sh", "game"),
        ("~/.unreal-gate/gate.py status; Tools/run.sh a", "game"),
        ("cd /tmp; cd '%s/Game' && ./Tools/run.sh" % t.dir, "game"),
        ("perl -e 'alarm 9; exec @ARGV' Tools/run.sh", "game"),
        ("(nohup Tools/run.sh > x.log 2>&1 &)", "game"),
        ("X=1 nice -n 5 zsh Tools/run.sh | tail -1", "game"),
        ("for i in 1 2; do Tools/run.sh $i; done", "game"),
        (UE + 'Build/BatchFiles/RunUAT.sh" BuildCookRun', "package"),
        (UE + 'Build/BatchFiles/Mac/Build.sh" G Mac Development', "build"),
        ('U=/Users/Shared/x; "$U/Binaries/Mac/UnrealEditor-Cmd" g.uproject -run=Cook', "package"),
        ("cat > go.sh <<'E'\nTools/run.sh\nE\nzsh go.sh", "game"),
        ("dotnet x/UnrealBuildTool.dll G Mac Development", "build"),
        ("Tools/look.sh", None),
        ("cat Tools/run.sh", None),
        ("grep -n 'Mac/UnrealEditor' Tools/run.sh", None),
        ("echo Tools/run.sh", None),
        ("git commit -m 'Tools/run.sh faster'", None),
        ("npm test", None),
        ("cat > n.md <<'E'\nTools/run.sh\nE\npython3 - n.md <<'E'\nprint(1)\nE", None),
        ("python3 - <<'E'\ns=open('n.md').read(); s=s.replace('a','Run `Tools/run.sh`')\nE", None),
        ("python3 - <<'E'\nimport subprocess\nsubprocess.run(['Tools/run.sh'])\nE", "game"),
        ("cat > notes.md <<'E'\nTools/run.sh\nE", None),
    ]:
        got = h(c)
        assert got == h(c, agent="codex") == want, "%r: %s, not %s" % (c, got, want)


def t_sandbox(t):
    env = dict(os.environ, UE_GATE_DIR=t.dir)
    os.makedirs(t.dir + "/tickets")
    cmd = '"%s/enter.sh" game P/x P/x/game s1\necho RAN' % GATE
    rules = (
        '(version 1)(allow default)(deny file-write* (subpath "%s"))(deny process-exec (literal "/bin/ps"))'
        % os.path.realpath(t.dir)
    )
    p = subprocess.run(
        ["/usr/bin/sandbox-exec", "-p", rules, "/bin/zsh", "-c", cmd],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    out = p.stdout.decode()
    assert p.returncode == -signal.SIGTERM and "runs in a sandbox" in out and "RAN" not in out, out


def t_sessions(t):
    """two Codex sessions started in the same minute have ids that begin the same: they still are two sessions"""
    got = []
    for sid in ("01a2b062-ed39-7cd1-9574-0cd1810fb517", "01a2b062-f0c4-76c2-84c1-f5ed7f0721c5"):
        o = subprocess.run(
            ["/usr/bin/python3", "-I", GATE + "/gate.py", "hook", "codex"],
            input=json.dumps(
                {
                    "session_id": sid,
                    "cwd": t.dir,
                    "tool_input": {"command": "/E/Engine/Binaries/Mac/UnrealEditor g.uproject"},
                }
            ).encode(),
            stdout=subprocess.PIPE,
        ).stdout
        got.append(re.search(r"codex-\w+", o.decode()).group(0))
    assert got == ["codex-810fb517", "codex-7f0721c5"], got


def one(name, f):
    t = T(name)
    try:
        f(t)
        results[name] = "ok"
    except BaseException as e:
        results[name] = "FAILED: %r" % e + "".join(
            "\n      out%d: %s" % (i, t.text(p)[-300:].replace("\n", " / ")) for i, p in enumerate(t.ps[:4])
        )
    finally:
        t.end()


T0 = time.time()
only = sys.argv[1:]
tests = {k[2:]: v for k, v in list(globals().items()) if k.startswith("t_") and (not only or k[2:] in only)}
th = [threading.Thread(target=one, args=x) for x in tests.items()]
for x in th:
    x.start()
for x in th:
    x.join()
for k in tests:
    print("%-18s %s" % (k, results[k]))
bad = sum(v != "ok" for v in results.values())
print("%d tests, %d failed, %.0f s" % (len(tests), bad, time.time() - T0))
shutil.rmtree(ROOT, ignore_errors=True)
sys.exit(bool(bad))
