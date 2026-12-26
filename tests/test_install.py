"""The installer, in an empty home folder made for the test.   python3 tests/test_install.py"""

import json
import os
import shutil
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = tempfile.mkdtemp(prefix="uegate-install-")
MINE = {
    "model": "opus",
    "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "my-own"}]}], "Stop": []},
}


def install(home, *args):
    env = {"HOME": home, "PATH": "/usr/bin:/bin"}
    p = subprocess.run(
        ["/usr/bin/python3", REPO + "/install.py", *args], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    )
    return p.returncode, p.stdout.decode()


def home(name, *folders):
    h = os.path.join(ROOT, name)
    for f in folders:
        os.makedirs(os.path.join(h, f))
    os.makedirs(h, exist_ok=True)
    return h


def read(*p):
    with open(os.path.join(*p)) as f:
        return json.load(f)


def write(data, *p):
    with open(os.path.join(*p), "w") as f:
        f.write(data if isinstance(data, str) else json.dumps(data))


def test_fresh():
    h = home("fresh", ".claude", ".codex")
    code, out = install(h)
    assert code == 0 and "/hooks" in out, out
    for f, agent in ((".claude/settings.json", "claude"), (".codex/hooks.json", "codex")):
        (group,) = read(h, f)["hooks"]["PreToolUse"]
        assert group["matcher"] == "Bash" and group["hooks"][0]["command"].endswith('gate.py" hook ' + agent)
    p = subprocess.run(
        [h + "/.unreal-gate/gate.py", "status"], env={"HOME": h, "PATH": "/usr/bin:/bin"}, stdout=subprocess.PIPE
    )
    assert p.returncode == 0 and b"Memory" in p.stdout, p.stdout


def test_out_again():
    h = home("out", ".claude", ".codex")
    install(h)
    rules = h + "/.codex/rules/unreal-gate.rules"
    assert os.path.exists(rules) and read(h, ".claude/settings.json")["permissions"]["allow"] == [
        "Bash(%s/.unreal-gate/enter.sh *)" % h
    ]
    assert install(h, "--uninstall")[0] == 0
    assert not os.path.exists(rules) and read(h, ".claude/settings.json") == {} and read(h, ".codex/hooks.json") == {}


def test_keeps_what_is_there():
    h = home("keeps", ".claude")
    write(MINE, h, ".claude/settings.json")
    os.chmod(h + "/.claude/settings.json", 0o600)
    assert install(h)[0] == 0
    now = read(h, ".claude/settings.json")
    assert (
        now["model"] == "opus"
        and now["hooks"]["PreToolUse"][0] == MINE["hooks"]["PreToolUse"][0]
        and len(now["hooks"]["PreToolUse"]) == 2
    )
    assert os.stat(h + "/.claude/settings.json").st_mode & 0o777 == 0o600
    assert read(h, ".claude/settings.json.before-unreal-gate") == MINE
    assert not os.path.exists(h + "/.codex"), "made a folder for a program that isn't there"
    assert "already" in install(h)[1] and read(h, ".claude/settings.json") == now, (
        "a second install changed something"
    )
    assert install(h, "--uninstall")[0] == 0 and read(h, ".claude/settings.json") == MINE, (
        "uninstall did not bring back what was there"
    )


def test_linked_settings():
    h = home("linked", ".claude", "dotfiles")
    write(MINE, h, "dotfiles/settings.json")
    os.symlink(h + "/dotfiles/settings.json", h + "/.claude/settings.json")
    assert install(h)[0] == 0
    assert (
        os.path.islink(h + "/.claude/settings.json")
        and len(read(h, "dotfiles/settings.json")["hooks"]["PreToolUse"]) == 2
    )


def test_broken_settings():
    h = home("broken", ".claude")
    write("{ not json", h, ".claude/settings.json")
    code, out = install(h)
    assert code == 1 and "changed nothing" in out, out
    with open(h + "/.claude/settings.json") as f:
        assert f.read() == "{ not json"


def test_nothing_there():
    code, out = install(home("none"))
    assert code == 1 and "neither" in out, out


bad = 0
for name, f in list(globals().items()):
    if name.startswith("test_"):
        try:
            f()
            print("%-24s ok" % name[5:])
        except Exception as e:
            bad += 1
            print("%-24s FAILED: %s %s" % (name[5:], type(e).__name__, e))
shutil.rmtree(ROOT, ignore_errors=True)
sys.exit(bool(bad))
