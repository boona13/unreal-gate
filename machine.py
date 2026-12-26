"""What this Mac has and what it is doing: limits, memory, disk, processes."""

import ctypes
import json
import os
import re
import subprocess

HOME = os.path.expanduser("~")
CODE = os.path.dirname(os.path.abspath(__file__))
STATE = os.environ.get("UE_GATE_DIR") or os.path.join(CODE, "state")
TESTING = bool(os.environ.get("UE_GATE_DIR"))
GB = 1e9

# The limits. Put a config.json next to this file to change them, for example {"margin_gb": 10, "need_gb": {"game": 14}}
CFG = {
    "margin_gb": 8,  # memory that must stay free after a run has grown to its full size, when others are running
    "alone_level": 20,  # % memory free that is enough when no other Unreal is open
    "disk_floor_gb": 25,  # no run starts below this
    "disk_each_gb": 10,  # and this much more for every run already going (films write a lot)
    "swap_busy_gb": 16,  # above this macOS is already overflowing to the disk: no second run
    "pause_disk_gb": 12,
    "pause_level": 8,  # nearly gone: pause the newest run
    "resume_disk_gb": 20,
    "resume_level": 20,  # room again: let it go on
    "max_wait_min": 180,
    "max_wait_disk_min": 10,
    "need_gb": {"game": 9.5, "editor": 10, "import": 9, "build": 8, "package": 12, "app": 5},
}
try:
    with open(os.path.join(STATE if TESTING else CODE, "config.json")) as _f:
        _c = json.load(_f)
    CFG["need_gb"].update(_c.pop("need_gb", {}))
    CFG.update(_c)
except Exception:
    pass

# ---------------------------------------------------------------- the machine
_libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)


def _sysctl(name, size):
    buf = ctypes.create_string_buffer(size)
    n = ctypes.c_size_t(size)
    if _libc.sysctlbyname(name.encode(), buf, ctypes.byref(n), None, ctypes.c_size_t(0)) != 0:
        raise OSError(name)
    return buf.raw[: n.value]


def machine(folder=None):
    """total memory, % free, swap in use, free disk (the fuller one of the Mac's own disk and the disk that folder is on)"""
    total = int.from_bytes(_sysctl("hw.memsize", 8), "little") / GB
    level = int.from_bytes(_sysctl("kern.memorystatus_level", 4), "little")
    swap = int.from_bytes(_sysctl("vm.swapusage", 32)[16:24], "little") / GB
    disk = []
    for place in ["/System/Volumes/Data"] + ([folder] if folder else []):
        try:
            st = os.statvfs(place)
            disk.append(st.f_bavail * st.f_frsize / GB)
        except OSError:
            pass
    m = {"total": total, "level": level, "swap": swap, "disk": min(disk)}
    if TESTING:
        try:
            with open(os.path.join(STATE, "fake.json")) as f:
                m.update(json.load(f))
        except Exception:
            pass
    return m


def usage(pid):
    """(memory in GB as Activity Monitor counts it, start mark) or None when the process is gone"""
    buf = ctypes.create_string_buffer(512)
    if _libc.proc_pid_rusage(int(pid), 0, buf) != 0:
        return None
    ctypes.set_errno(0)
    info = ctypes.create_string_buffer(136)
    if _libc.proc_pidinfo(int(pid), 3, ctypes.c_uint64(0), info, 136) <= 0 and ctypes.get_errno() == 3:
        return None  # it has ended, its parent just did not collect it yet
    return int.from_bytes(buf.raw[72:80], "little") / GB, int.from_bytes(buf.raw[80:88], "little")


def alive(pid, start=None):
    if not pid:
        return False
    u = usage(pid)
    if u is None:
        return False
    return start is None or u[1] == start


UNREAL_PROC = re.compile(
    r"^/(?:(?! -).)*?/Binaries/Mac/(UnrealEditor(-Mac-\w+)?(-Cmd)?(\.app/Contents/MacOS/UnrealEditor[\w-]*)?|ShaderCompileWorker)( |$)"
)
HEAVY_PROC = re.compile(
    r"^/(?:(?! -).)*?/Binaries/Mac/(UnrealEditor|ShaderCompileWorker)|(UnrealBuildTool|AutomationTool)\.dll|\.app/Contents/MacOS/"
)
if TESTING:
    _t = r"^[^-]*[Pp]ython3? -Ic .*FAKE-UNREAL-" + os.path.basename(STATE) + r"$"
    UNREAL_PROC = re.compile(_t)
    HEAVY_PROC = re.compile(_t)


def processes():
    out = subprocess.run(["/bin/ps", "-axwwo", "pid=,ppid=,pgid=,command="], stdout=subprocess.PIPE).stdout.decode(
        "utf8", "replace"
    )
    procs = {}
    for line in out.split("\n"):
        p = line.split(None, 3)
        if len(p) == 4:
            procs[int(p[0])] = (int(p[1]), int(p[2]), p[3])
    return procs


def family(root, procs, group=False):
    """a process and everything under it; group: also what it left running in its own process group"""
    kids = {}
    for pid, (pp, _, _) in procs.items():
        kids.setdefault(pp, []).append(pid)
    seen, todo = set(), [root] + ([p for p, v in procs.items() if v[1] == root] if group else [])
    while todo:
        x = todo.pop()
        if x in seen:
            continue
        seen.add(x)
        todo += kids.get(x, [])
    return seen


_app = re.compile(r"^(/.*?\.app)/Contents/MacOS/")


def is_unreal(cmd):
    """an editor, a cook, or a packaged Unreal game"""
    if UNREAL_PROC.search(cmd):
        return "ShaderCompileWorker" not in cmd[:200]
    m = _app.match(cmd)
    return bool(m) and os.path.isdir(m.group(1) + "/Contents/UE")
