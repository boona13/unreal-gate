"""The real `claude` and `codex` programs with the gate installed, in an empty home folder and with a pretend model.

  python3 tests/test_agents.py [claude] [codex]

It needs no account, sends nothing to anyone and starts no Unreal: the "engine" is a small script in the same kind of folder.
A program that isn't on this Mac is skipped. CLAUDE_BIN and CODEX_BIN name one that isn't on the PATH.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tests"))
from mock_api import MockApi  # noqa: E402

ROOT = os.path.realpath(tempfile.mkdtemp(prefix="uegate-agents-"))
BIN = {n: os.environ.get(n.upper() + "_BIN") or shutil.which(n) for n in ("claude", "codex")}


class Home:
    """a new home folder with the gate in it, a pretend engine and a small project"""

    def __init__(self, name, agent, commands, extra=None, rules="", trust=True):
        self.home, self.agent, self.trust = os.path.join(ROOT, name), agent, trust
        self.api = MockApi(commands, extra)
        os.makedirs(self.home + "/." + agent)
        os.makedirs(self.home + "/Game/Tools")
        engine = self.home + "/UE-5.5/Engine/Binaries/Mac"
        os.makedirs(engine)
        self.file(
            "UE-5.5/Engine/Binaries/Mac/UnrealEditor-Cmd",
            '#!/bin/sh\n"$HOME/.unreal-gate/gate.py" inside && echo "ENGINE RAN, with a place" || echo "ENGINE RAN, no place"\n',
            0o755,
        )
        self.file("Game/Game.uproject", "{}")
        self.file(
            "Game/Tools/film.sh", '#!/bin/zsh\n"%s/UnrealEditor-Cmd" "$PWD/Game.uproject" -game\n' % engine, 0o755
        )
        if agent == "codex":
            self.file(
                ".codex/config.toml",
                rules + '\nmodel = "gpt-5.5"\nmodel_provider = "mock"\n[model_providers.mock]\nname = "mock"\n'
                'base_url = "%s/v1"\nwire_api = "responses"\n[projects."%s/Game"]\ntrust_level = "trusted"\n'
                % (self.api.url, self.home),
            )
        self.env = {"HOME": self.home, "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "SHELL": "/bin/zsh", "TERM": "dumb"}
        out = subprocess.run(
            ["/usr/bin/python3", REPO + "/install.py"], env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
        )
        assert out.returncode == 0, out.stdout.decode()
        # this Mac may be busy with real work while the tests run: the limits are not what is tested here
        self.file(
            ".unreal-gate/config.json",
            json.dumps(
                {
                    "alone_level": 1,
                    "margin_gb": -500,
                    "disk_floor_gb": 0,
                    "disk_each_gb": 0,
                    "swap_busy_gb": 999,
                    "pause_level": 0,
                    "pause_disk_gb": 0,
                }
            ),
        )

    def file(self, name, text, mode=0o644):
        with open(os.path.join(self.home, name), "w") as f:
            f.write(text)
        os.chmod(os.path.join(self.home, name), mode)

    def go(self, *args):
        if self.agent == "claude":
            cmd = [BIN["claude"], "-p", "go", "--model", "claude-sonnet-4-6", *args]
            self.env.update(
                ANTHROPIC_BASE_URL=self.api.url,
                ANTHROPIC_API_KEY="not-a-key",
                CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
            )
        else:
            # the trust question can only be answered by a person in /hooks; this flag stands in for that answer
            cmd = [
                BIN["codex"],
                "exec",
                "--skip-git-repo-check",
                *(["--dangerously-bypass-hook-trust"] if self.trust else []),
                *args,
                "go",
            ]
        p = subprocess.run(
            cmd,
            cwd=self.home + "/Game",
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=60,
        )
        self.said = p.stdout.decode("utf8", "replace")
        self.api.close()
        return self.api.results()

    def starts(self):
        try:
            with open(self.home + "/.unreal-gate/state/gate.log") as f:
                return [line for line in f if " start " in line]
        except FileNotFoundError:
            return []


def through_the_gate(h, results):
    assert len(results) == 2, (results, h.said[-1500:])
    assert "ENGINE RAN, with a place" in results[0] and "Unreal gate: go. Game/film.sh" in results[0], results[0]
    assert "Unreal gate" not in results[1] and "plain" in results[1], "an ordinary command was touched: " + results[1]
    assert len(h.starts()) == 1, h.starts()


COMMANDS = ["Tools/film.sh", "echo plain"]
FULL = 'approval_policy = "never"\nsandbox_mode = "danger-full-access"'


def test_claude():
    h = Home("claude", "claude", COMMANDS)
    through_the_gate(h, h.go("--allowedTools", "Bash"))


def test_claude_still_asks():
    """without permission for the command it does not run: the gate gives no permission of its own"""
    h = Home("claude-asks", "claude", COMMANDS[:1])
    results = h.go()
    assert results and "ENGINE RAN" not in results[0] and not h.starts(), results


def test_claude_rule_for_the_script():
    """a rule that allows the script is enough, as it was before: the installer adds one for the gate's own line"""
    h = Home("claude-rule", "claude", COMMANDS[:1])
    results = h.go("--allowedTools", "Bash(Tools/film.sh)")
    assert results and "ENGINE RAN" in results[0], results


def test_claude_no_room():
    """no room at all: nothing runs, and the agent is told why"""
    h = Home("claude-full", "claude", COMMANDS[:1])
    h.file(".unreal-gate/config.json", '{"disk_floor_gb": 9999999, "max_wait_disk_min": 0.02}')
    results = h.go("--allowedTools", "Bash")
    assert "NOT STARTED" in results[0] and "ENGINE RAN" not in results[0], results
    print("   what Claude is told: " + results[0].replace("\n", " / ")[:300])


def test_codex_no_room():
    h = Home("codex-full", "codex", COMMANDS[:1], rules=FULL)
    h.file(".unreal-gate/config.json", '{"disk_floor_gb": 9999999, "max_wait_disk_min": 0.02}')
    results = h.go()
    assert "NOT STARTED" in results[0] and "ENGINE RAN" not in results[0], results
    print("   what Codex is told: " + results[0].replace("\n", " / ")[:400])


def test_codex_rule_for_the_script():
    """the same for Codex: a script that its rules allow outside the sandbox still runs without a question"""
    h = Home(
        "codex-rule",
        "codex",
        COMMANDS[:1],
        {"sandbox_permissions": "require_escalated", "justification": "test"},
        'approval_policy = "on-request"\nsandbox_mode = "workspace-write"',
    )
    h.file(".codex/rules/default.rules", 'prefix_rule(pattern=["Tools/film.sh"], decision="allow")\n')
    results = h.go()
    assert "ENGINE RAN, with a place" in results[0], results


def test_codex():
    h = Home("codex", "codex", COMMANDS, rules=FULL)
    through_the_gate(h, h.go())


def test_codex_before_trust():
    """until a person trusts the hook Codex leaves it out, and commands run as before"""
    h = Home("codex-untrusted", "codex", COMMANDS[:1], rules=FULL, trust=False)
    results = h.go()
    assert "ENGINE RAN" in results[0] and not h.starts(), results


def test_codex_still_asks():
    """a command that needs approval still needs it"""
    h = Home(
        "codex-asks",
        "codex",
        COMMANDS[:1],
        {"sandbox_permissions": "require_escalated", "justification": "test"},
        'approval_policy = "on-request"\nsandbox_mode = "workspace-write"',
    )
    results = h.go()
    assert "ENGINE RAN" not in results[0] and not h.starts(), results


def test_codex_sandbox():
    """in the sandbox Unreal can't start: say so at once, and what to do"""
    h = Home(
        "codex-sandbox",
        "codex",
        COMMANDS[:1],
        rules='approval_policy = "on-request"\nsandbox_mode = "workspace-write"',
    )
    results = h.go()
    assert "runs in a sandbox" in results[0] and "ENGINE RAN" not in results[0], results


bad = 0
for name, f in list(globals().items()):
    if name.startswith("test_") and (len(sys.argv) < 2 or name.split("_")[1] in sys.argv[1:]):
        if not BIN[name.split("_")[1]]:
            print("%-30s skipped, the program isn't here" % name[5:])
            continue
        try:
            f()
            print("%-30s ok" % name[5:])
        except Exception as e:
            bad += 1
            print("%-30s FAILED: %s %s" % (name[5:], type(e).__name__, str(e)[:1500]))
if not bad:
    shutil.rmtree(ROOT, ignore_errors=True)
else:
    print("kept to look at: " + ROOT)
sys.exit(bool(bad))
