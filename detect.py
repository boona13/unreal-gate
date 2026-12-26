"""Does this shell command start Unreal?

The hook has to answer before the command runs, so this reads the command the way a shell would, roughly, and follows it
into the scripts it calls. It never runs anything. When it can't tell, the answer is no and the command runs as it is.
"""

import os
import re
import time

from machine import CODE, HOME

LAUNCH = [
    ("package", re.compile(r"BatchFiles/RunUAT|(^|/)RunUAT\.(sh|command)|AutomationTool(\.dll|$)")),
    (
        "build",
        re.compile(
            r"BatchFiles/Mac/(Build|RunUBT|GenerateProjectFiles)\.sh|BatchFiles/RunUBT|UnrealBuildTool(\.dll|$)"
        ),
    ),
    ("editor", re.compile(r"(^|/)UnrealEditor(-Mac-\w+)?(-Cmd)?(\.app(/Contents/MacOS/UnrealEditor[\w-]*)?/?)?$")),
]
ANY = re.compile(r"Mac/UnrealEditor|UnrealEditor-Cmd|UnrealEditor\.app|BatchFiles/|RunUAT|UnrealBuildTool")
READERS = set(
    "grep egrep fgrep rg ps pgrep pkill killall kill ls cat bat sed awk head tail echo print printf find file stat du df wc git codesign otool nm strings test [ [[ "
    "md5 shasum diff cmp cp mv rm mkdir ln touch chmod xattr tee sort uniq cut tr less open-n lipo lsof plutil defaults mdfind which type whence man jq return exit local "
    "export typeset declare readonly set unset cd pushd popd trap wait sleep read shift for case in select function let alias".split()
)
SKIP = {
    "nohup",
    "time",
    "command",
    "exec",
    "builtin",
    "noglob",
    "sudo",
    "!",
    "if",
    "then",
    "else",
    "elif",
    "do",
    "while",
    "until",
    "stdbuf",
    "arch",
    "env",
    "caffeinate",
    "nice",
    "timeout",
    "gtimeout",
    "taskpolicy",
    "xargs",
    "setsid",
    "script",
    "-",
    "coproc",
    "eval",
}
TAKES = {
    "nice": {"-n"},
    "caffeinate": {"-t", "-w"},
    "timeout": {"-s", "-k"},
    "gtimeout": {"-s", "-k"},
    "taskpolicy": {"-c", "-d", "-g", "-t", "-l", "-p"},
    "xargs": {"-n", "-P", "-I", "-L", "-s", "-E"},
    "env": {"-u", "-C", "-S"},
    "sudo": {"-u", "-g"},
    "stdbuf": set(),
    "arch": set(),
    "script": set(),
}
SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
INTERP = {"python", "python3", "node", "ruby", "perl", "osascript", "bun", "deno"}
SCRIPT_EXT = (".sh", ".zsh", ".bash", ".command", ".py", ".mjs", ".cjs", ".js", ".rb", ".pl")
OWN = re.compile(r"unreal-gate/(tests/)?\w+\.py$")  # another copy of the gate, it only talks about Unreal
RANK = {"app": 0, "editor": 1, "import": 2, "game": 3, "build": 4, "package": 5}


def split_heredocs(text):
    """text without heredoc bodies, and [(line that opened it, body)]"""
    out, docs, lines, i = [], [], text.split("\n"), 0
    rx = re.compile(r"(?<!<)<<(-?)\s*(['\"\\]?)([A-Za-z_][\w-]*)\2(?!<)")
    while i < len(lines):
        line = lines[i]
        out.append(line)
        i += 1
        for m in rx.finditer(line):
            body = []
            while i < len(lines) and (lines[i].lstrip("\t") if m.group(1) else lines[i]) != m.group(3):
                body.append(lines[i])
                i += 1
            i += 1
            docs.append((line, "\n".join(body)))
    return "\n".join(out), docs


def simple_commands(text):
    """rough split of shell text into commands, each a list of words with the quotes taken off"""
    cmds, words, cur, had = [], [], [], False
    i, n, dq = 0, len(text), False

    def endw():
        nonlocal cur, had
        if cur or had:
            words.append("".join(cur))
        cur, had = [], False

    def endc():
        nonlocal words
        endw()
        if words:
            cmds.append(words)
        words = []

    stack = []
    while i < n:
        c = text[i]
        if c == "\\" and i + 1 < n:
            if text[i + 1] != "\n":
                cur.append(text[i + 1])
            i += 2
            continue
        if c == "'" and not dq:
            j = text.find("'", i + 1)
            j = n if j < 0 else j
            cur.append(text[i + 1 : j])
            had = True
            i = j + 1
            continue
        if c == '"':
            dq = not dq
            had = True
            i += 1
            continue
        if c == "$" and text[i : i + 2] == "${":
            d, j = 0, i + 1
            while j < n:
                if text[j] == "{":
                    d += 1
                elif text[j] == "}":
                    d -= 1
                    if d == 0:
                        break
                j += 1
            cur.append(text[i : j + 1])
            i = j + 1
            continue
        if c == "$" and text[i : i + 2] == "$(" and text[i : i + 3] != "$((":
            stack.append((words, cur, had, dq))
            words, cur, had, dq = [], [], False, False
            i += 2
            continue
        if c == ")" and stack and not dq:
            inner = " ".join(words + ["".join(cur)])
            endc()
            words, cur, had, dq = stack.pop()
            cur.append("$(" + inner + ")")
            had = True
            i += 1
            continue
        if dq:
            cur.append(c)
            i += 1
            continue
        if c == "#" and not cur and not had:
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if c in " \t":
            endw()
            i += 1
            continue
        if c == "&" and (text[i + 1 : i + 2] == ">" or (cur and cur[-1] in "<>") or (i and text[i - 1] in "<>")):
            cur.append(c)
            i += 1
            continue
        if c in "\n;|&(){}`":
            endc()
            i += 1
            continue
        cur.append(c)
        i += 1
    endc()
    while stack:
        words, cur, had, dq = stack.pop()
        endc()
    return cmds


class Scan:
    def __init__(self, cwd):
        self.cwd = cwd
        self.cwds = [cwd]
        self.hits = []
        self.seen = set()
        self.t0 = time.time()

    def expand(self, w, env, here):
        def sub(m):
            name, mods = m.group(1) or m.group(3), m.group(2) or ""
            if name == "0" and here:
                v = os.path.join(here[0], here[1])
                mods = mods.replace(":A", "").replace(":a", "")
            else:
                v = env.get(name)
            if mods.startswith(":-") and not v:
                return mods[2:]
            if v is None:
                return m.group(0)
            for x in re.findall(r":([hAat])", mods):
                v = os.path.dirname(v) if x == "h" else os.path.basename(v) if x == "t" else v
            return v

        for _ in range(3):
            n = re.sub(r"\$\{(\w+)((?::[^}]*)?)\}|\$(\w+)", sub, w)
            if n == w:
                break
            w = n
        if here and re.search(r"dirname\s+\S*\$\{?(0|BASH_SOURCE)|dirname -- ", w):
            w = re.sub(r"\$\(.*\)", lambda _: here[0], w)
        return w.replace("~/", HOME + "/", 1) if w.startswith("~/") else w

    def find(self, w, here, made):
        base = os.path.basename(w)
        if not base or not re.match(r"^[\w.+ -]+$", base):
            return None
        for k, v in made.items():
            if os.path.basename(k) == base:
                return (k, v)
        dirs = self.cwds[::-1][:6] + ([here[0], os.path.dirname(here[0])] if here else [])
        cand = [w] if os.path.isabs(w) and "$" not in w else [os.path.join(d, w) for d in dirs if "$" not in w]
        if "$" in w or not cand:
            cand += [os.path.join(d, s, base) for d in dirs for s in ("", "Tools", "Scripts")]
        for p in cand:
            try:
                if os.path.isfile(p) and os.path.getsize(p) < 400000:
                    with open(p, "rb") as f:
                        raw = f.read()
                    if b"\0" in raw[:2000]:
                        return None
                    return (os.path.normpath(p), raw.decode("utf8", "replace"))
            except OSError:
                pass
        return None

    def hit(self, kind, words, name):
        a = " ".join(words)
        if kind == "editor":
            kind = (
                "package"
                if re.search(r"-run=Cook", a, re.I)
                else "import"
                if re.search(r"-run=|-ExecutePythonScript", a, re.I)
                else "game"
                if re.search(r"(^|\s)-game\b", a)
                else "editor"
            )
        self.hits.append((kind, a, name))

    def script(self, found, name, depth, made):
        path, text = found
        if path in self.seen or depth > 5 or path.startswith(CODE + "/") or OWN.search(path):
            return
        self.seen.add(path)
        here = (os.path.dirname(os.path.join(self.cwd, path)), os.path.basename(path))
        first = text[:80].split("\n")[0]
        if (
            path.endswith((".py", ".mjs", ".cjs", ".js", ".rb", ".pl"))
            or ("python" in first and "#!" in first)
            or ("node" in first and "#!" in first)
        ):
            self.code(text, name or here[1], here, depth, made, path.endswith((".rb", ".pl")))
        else:
            self.shell(text, name or here[1], here, depth, made)

    def code(self, text, name, here, depth, made, ticks=False):
        text = re.sub(
            r"(?ms)^\s*(\"\"\"|\'\'\').*?\1", "", text, count=1
        )  # what a script says about itself is not what it does
        if not re.search(
            r"subprocess|os\.(system|popen|exec|spawn|posix_spawn)|Popen|child_process|exec\w*\(|spawn\w*\(|system\("
            + ("|`" if ticks else ""),
            text,
        ):
            return  # only Ruby and Perl run what stands between backticks
        for line in text.split("\n"):
            s = line.strip()
            if s.startswith(("#", "//", "*")) or re.search(r"\b(pgrep|pkill|grep|killall)\b|['\"]ps['\" ]", s):
                continue
            if re.search(r"Mac/UnrealEditor|UnrealEditor-Cmd|BatchFiles/|RunUAT", s):
                self.hit("build" if "Build.sh" in s else "package" if "RunUAT" in s else "editor", [s], name)
            for m in re.finditer(r"[\w./${}~-]+\.(?:sh|zsh|command)\b", s):
                f = self.find(m.group(0), here, made)
                if f:
                    self.script(f, name, depth + 1, made)

    def shell(self, text, name, here, depth, made, env=None):
        if time.time() - self.t0 > 1.5 or depth > 8:
            return
        env = dict(env or {})
        made = dict(made)
        body, docs = split_heredocs(text)
        for line, doc in docs:
            m = re.search(r">>?\s*(\"[^\"]+\"|'[^']+'|[^\s;|&<>]+)", re.sub(r"<<-?\s*\S+", "", line))
            if m and not re.search(r"\b(python3?|node|zsh|bash|sh)\b[^|;&]*<<", line):
                made[self.expand(m.group(1).strip("\"'"), env, here)] = doc
            elif re.search(r"\b(python3?|node|ruby|perl)\b", line):
                self.code(doc, name, here, depth + 1, made, bool(re.search(r"\b(ruby|perl)\b", line)))
            elif re.search(r"\b(zsh|bash|sh)\b", line):
                self.shell(doc, name, here, depth + 1, made, env)
        for words in simple_commands(body):
            if time.time() - self.t0 > 1.5:
                return
            self.command(words, name, here, depth, made, env)

    def command(self, words, name, here, depth, made, env):
        w = list(words)
        while w:
            m = re.match(r"^([A-Za-z_]\w*)\+?=(.*)$", w[0], re.S)
            if m:
                env[m.group(1)] = self.expand(m.group(2), env, here)
                w.pop(0)
                continue
            if re.match(r"^\d*[<>]", w[0]):
                w = w[2:] if re.match(r"^\d*[<>]+&?$", w[0]) else w[1:]
                continue
            if w[0] in ("export", "local", "typeset", "readonly", "declare") and len(w) > 1:
                for x in w[1:]:
                    m = re.match(r"^([A-Za-z_]\w*)=(.*)$", x, re.S)
                    if m:
                        env[m.group(1)] = self.expand(m.group(2), env, here)
                return
            if len(w) > 1 and re.match(r"^\$\{?\w+(\[@\])?\}?$", w[0]):  # $low prog …: a prefix kept in a variable
                x = self.expand(w[0], env, here).split()
                if not x or x[0].startswith("$") or x[0] in SKIP:
                    w = x[1:] and x + w[1:] or w[1:]
                    continue
            b = os.path.basename(w[0])
            if b in SKIP:
                k = w.pop(0)
                takes = TAKES.get(b)
                if b == "eval" and w:
                    self.shell(" ".join(w), name, here, depth + 1, made, env)
                    return
                while w and takes is not None and (w[0].startswith("-") or (b == "env" and "=" in w[0])):
                    o = w.pop(0)
                    if o in takes and w:
                        w.pop(0)
                if b in ("timeout", "gtimeout") and w:
                    w.pop(0)
                continue
            break
        if not w:
            return
        cmd = self.expand(w[0], env, here)
        base = os.path.basename(cmd)
        args = [self.expand(x, env, here) for x in w[1:]]
        if base in ("cd", "pushd"):
            a = [x for x in args if not x.startswith("-")]
            if a and "$(" not in a[0]:
                d = os.path.normpath(os.path.join(self.cwds[-1], os.path.expanduser(a[0])))
                if d not in self.cwds and os.path.isdir(d):
                    self.cwds.append(d)
                elif d in self.cwds:
                    self.cwds.remove(d)
                    self.cwds.append(d)
            return
        if base in READERS:
            return
        if (
            base == "perl"
            and len(args) > 2
            and args[0] == "-e"
            and re.search(r"exec|system", args[1])
            and "@ARGV" in args[1]
        ):
            self.command(
                words[words.index(args[1]) + 1 :] if args[1] in words else args[2:], name, here, depth, made, env
            )
            return
        if base == "open":
            for a in args:
                if re.search(r"\.uproject$|UnrealEditor(\.app)?/?$", a):
                    self.hit("editor", args, name)
                elif a.rstrip("/").endswith(".app") and os.path.isdir(os.path.join(self.cwd, a, "Contents/UE")):
                    self.hit("app", args, name)
            return
        for kind, rx in LAUNCH:
            if rx.search(cmd):
                self.hit(kind, args, name)
                return
        if any(re.match(r"^-(RenderOffscreen|ResX=|ForceRes|nullrhi|game$|abslog=)", a, re.I) for a in args):
            self.hit("app", args, name)
            return  # a packaged game, whatever it is called
        m = re.match(r"^(.*\.app)/Contents/MacOS/[^/]+$", cmd)
        if m and os.path.isdir(os.path.join(self.cwd, m.group(1), "Contents/UE")):
            self.hit("app", args, name)
            return
        if re.match(r"^(python|node)[\d.]*$", base):
            base = re.match(r"^[a-z]+", base).group(0)
        if base in SHELLS or base in (".", "source") or base in INTERP or base == "dotnet":
            i = 0
            while i < len(args):
                a = args[i]
                if a in ("-c", "-e", "-lc", "-ic", "-m") and base != "dotnet":
                    if i + 1 < len(args) and a != "-m":
                        if base in SHELLS:
                            self.shell(args[i + 1], name, here, depth + 1, made, env)
                        else:
                            self.code(args[i + 1], name, here, depth + 1, made, base in ("ruby", "perl"))
                    return
                if a == "-":
                    return  # it reads the script from what follows, the other words are for that script
                if a.startswith("-") or re.match(r"^\d*[<>]", a):
                    i += 1
                    continue
                if base == "dotnet":
                    for kind, rx in LAUNCH:
                        if rx.search(a):
                            self.hit(kind, args, name)
                    return
                f = self.find(a, here, made)
                if f:
                    self.script(f, name or os.path.basename(a), depth + 1, made)
                return
            return
        if "/" in w[0] or base.endswith(SCRIPT_EXT):
            f = self.find(cmd, here, made)
            if f and (base.endswith(SCRIPT_EXT) or f[1].startswith("#!")):
                self.script(f, name or base, depth + 1, made)


def project_of(cwd, text, hits):
    m = re.search(r"([\w-]+)\.uproject", text + " " + " ".join(h[1] for h in hits))
    if m:
        return m.group(1)
    d = cwd
    for _ in range(6):
        try:
            for n in os.listdir(d):
                if n.endswith(".uproject"):
                    return n[:-9]
        except OSError:
            pass
        d = os.path.dirname(d)
    return os.path.basename(cwd) or "unreal"


def classify(command, cwd):
    s = Scan(cwd)
    s.shell(command, "", None, 0, {})
    if not s.hits:
        return None
    kind, _, name = max(s.hits, key=lambda h: RANK[h[0]])
    clean = lambda x: re.sub(r"[^\w.+-]", "-", x)[:40]
    where = cwd
    for p in s.seen:
        d = os.path.dirname(p)
        d = os.path.dirname(d) if os.path.basename(d).lower() in ("tools", "scripts") else d
        if any(n.endswith(".uproject") for n in (os.listdir(d) if os.path.isdir(d) else [])):
            where = d
            break
    proj = clean(project_of(where, command, s.hits))
    name = clean(name or kind)
    return {"kind": kind, "label": proj + "/" + name if name != kind else proj, "key": proj + "/" + name + "/" + kind}
