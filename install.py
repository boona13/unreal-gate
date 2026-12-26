#!/usr/bin/python3
"""Set up the Unreal gate for Claude Code and Codex on this Mac.

  python3 install.py               for each of the two that is on this Mac
  python3 install.py --claude      only Claude Code
  python3 install.py --codex       only Codex
  python3 install.py --uninstall   take the hooks out again

It copies the gate to ~/.unreal-gate and adds one hook to ~/.claude/settings.json and to ~/.codex/hooks.json.
It also adds one permission rule for the gate's own waiting line, so a script you have allowed still runs without a question.
Everything else in those files stays as it is, and a copy of the old file is kept next to it.
Run it again to update.
"""

import json
import os
import shlex
import shutil
import sys

HOME = os.path.expanduser("~")
HERE = os.path.dirname(os.path.abspath(__file__))
PLACE = os.path.join(HOME, ".unreal-gate")
FILES = ["gate.py", "detect.py", "machine.py", "enter.sh", "README.md", "LICENSE"]
CLAUDE = os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(HOME, ".claude"), "settings.json")
CODEX = os.path.join(os.environ.get("CODEX_HOME") or os.path.join(HOME, ".codex"), "hooks.json")
CODEX_RULES = os.path.join(os.path.dirname(CODEX), "rules", "unreal-gate.rules")
RULE = "Bash(%s *)" % shlex.quote(os.path.join(PLACE, "enter.sh"))
COMMAND = '/usr/bin/env -u DEVELOPER_DIR /usr/bin/python3 -I "$HOME/.unreal-gate/gate.py" hook %s'


class Stop(Exception):
    pass


def ours(hook):
    return isinstance(hook, dict) and "unreal-gate/gate.py" in str(hook.get("command", ""))


def change(path, command, rule=None):
    """put our hook (and permission rule) into a settings file, or take it out when command is None; True if it changed"""
    path = os.path.realpath(path)  # some people keep their settings elsewhere and link to them
    old = ""
    if os.path.exists(path):
        with open(path) as f:
            old = f.read()
    try:
        data = json.loads(old) if old.strip() else {}
        groups = data.setdefault("hooks", {}).setdefault("PreToolUse", [])
        assert isinstance(groups, list)
        if rule:
            allow = data.setdefault("permissions", {}).setdefault("allow", [])
            assert isinstance(allow, list)
    except (ValueError, AttributeError, AssertionError):
        raise Stop("%s is not in the form I expect, so I changed nothing in it. Repair it and run this again." % path)
    before = json.dumps(data, sort_keys=True)
    if rule and command and rule not in allow:
        allow.append(rule)
    if rule and not command:
        data["permissions"]["allow"] = [x for x in allow if x != rule]
        for box, key in ((data["permissions"], "allow"), (data, "permissions")):
            if not box[key]:
                del box[key]
    for g in groups[:]:
        if isinstance(g, dict) and any(ours(h) for h in g.get("hooks", [])):
            g["hooks"] = [h for h in g["hooks"] if not ours(h)]
            if not g["hooks"]:
                groups.remove(g)
    if command:
        groups.append({"matcher": "Bash", "hooks": [{"type": "command", "command": command, "timeout": 15}]})
    else:
        if not groups:
            del data["hooks"]["PreToolUse"]
        if not data["hooks"]:
            del data["hooks"]
        if not old:
            return False
    if old and json.dumps(data, sort_keys=True) == before:
        return False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if old and not os.path.exists(path + ".before-unreal-gate"):
        shutil.copy2(path, path + ".before-unreal-gate")
    new = path + ".new"
    with open(new, "w") as f:
        f.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    if old:
        shutil.copymode(path, new)
    os.replace(new, path)
    return True


def main():
    args = sys.argv[1:]
    if [a for a in args if a not in ("--claude", "--codex", "--uninstall")]:
        print(__doc__)
        return 2
    if sys.platform != "darwin":
        raise Stop("The Unreal gate works on a Mac only, for now.")
    if not os.access("/usr/bin/python3", os.X_OK) or os.system("/usr/bin/python3 -c pass >/dev/null 2>&1"):
        raise Stop("Install Apple's command line tools first: xcode-select --install")
    both = "--claude" not in args and "--codex" not in args
    claude = "--claude" in args or (both and os.path.isdir(os.path.dirname(CLAUDE)))
    codex = "--codex" in args or (both and os.path.isdir(os.path.dirname(CODEX)))
    if "--uninstall" in args:
        for path in ([CLAUDE] if claude else []) + ([CODEX] if codex else []):
            print(
                "Hook taken out of " + path
                if change(path, None, RULE if path == CLAUDE else None)
                else "Nothing to take out of " + path
            )
        if codex and os.path.exists(CODEX_RULES):
            os.unlink(CODEX_RULES)
        print("Runs that have started are not touched. When none is left you can delete " + PLACE)
        return 0
    if not claude and not codex:
        raise Stop("I found neither Claude Code (~/.claude) nor Codex (~/.codex). Name one: --claude or --codex")
    if os.path.realpath(HERE) != os.path.realpath(PLACE):
        os.makedirs(PLACE, exist_ok=True)
        for name in FILES:
            # a new file first, then swap: a session may be using the old one at this moment
            shutil.copy2(os.path.join(HERE, name), os.path.join(PLACE, name + ".new"))
            os.replace(os.path.join(PLACE, name + ".new"), os.path.join(PLACE, name))
    print("The gate is in " + PLACE)
    if claude:
        print(
            (
                "Claude Code: hook added to "
                if change(CLAUDE, COMMAND % "claude", RULE)
                else "Claude Code: hook was there already, "
            )
            + CLAUDE
        )
    if codex:
        print(
            ("Codex: hook added to " if change(CODEX, COMMAND % "codex") else "Codex: hook was there already, ")
            + CODEX
        )
        os.makedirs(os.path.dirname(CODEX_RULES), exist_ok=True)
        with open(CODEX_RULES, "w") as f:
            f.write(
                "# The gate's own line, which only waits for a place in the queue. What comes after it is judged as before.\n"
            )
            f.write('prefix_rule(pattern=[%s], decision="allow")\n' % json.dumps(os.path.join(PLACE, "enter.sh")))
        print(
            "  One more step: Codex runs a new hook only after you trust it. Start codex, type /hooks and trust it."
        )
    print("See what runs and waits:  ~/.unreal-gate/gate.py status")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Stop as e:
        print(e, file=sys.stderr)
        sys.exit(1)
