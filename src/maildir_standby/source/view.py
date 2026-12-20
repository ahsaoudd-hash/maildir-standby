"""msb-view (SOURCE): keep a read-only view of exactly the paths the standby may read.

Every path from the adapter (mailboxes + config) is bind-mounted read-only at the same path under
[source] view_dir. The ssh gate serves rsync with `rrsync -ro <view_dir>`, so the standby key can read
mail and mail config - and nothing else on the server (no web files, no /root, no /etc/shadow).

usage: msb-view refresh | list | clear
"""
import os
import subprocess
import sys

from ..adapters import load
from ..config import Config


def mounts_under(view):
    out = []
    with open("/proc/self/mountinfo") as f:
        for line in f:
            mp = line.split()[4].encode().decode("unicode_escape")
            if mp == view or mp.startswith(view + "/"):
                out.append(mp)
    return out


def _run(*argv):
    r = subprocess.run(argv, capture_output=True, text=True)
    if r.returncode != 0:
        print("msb-view: %s: %s" % (" ".join(argv), r.stderr.strip()), file=sys.stderr)
    return r.returncode == 0


def refresh(cfg, quiet=False):
    view = cfg.get("source", "view_dir").rstrip("/")
    want = []
    for p in load(cfg).view_paths():
        if os.path.exists(p):
            want.append(p.rstrip("/"))
    extra = [p.strip().rstrip("/") for p in cfg.getlist("sync", "extra_paths") if os.path.exists(p.strip())]
    want = sorted(set(want + extra))
    # parents first, so nested paths land inside their parent's mount
    have = set(mounts_under(view))
    added = 0
    os.makedirs(view, mode=0o755, exist_ok=True)
    for p in want:
        target = view + p
        if target in have:
            continue
        if os.path.isdir(p):
            os.makedirs(target, exist_ok=True)
        else:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            if not os.path.exists(target):
                open(target, "a").close()
        if _run("mount", "--bind", p, target) and _run("mount", "-o", "remount,bind,ro", target):
            added += 1
    # drop mounts that are no longer wanted (deepest first)
    removed = 0
    for mp in sorted(have, key=len, reverse=True):
        if mp != view and mp[len(view):] not in want and not any(mp.startswith(view + w + "/") for w in want):
            if _run("umount", "-l", mp):
                removed += 1
    if not quiet:
        print("view %s: %d paths, %d added, %d removed" % (view, len(want), added, removed))
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    cfg = Config()
    cmd = argv[0] if argv else "refresh"
    if cmd == "refresh":
        return refresh(cfg)
    if cmd == "list":
        for p in mounts_under(cfg.get("source", "view_dir").rstrip("/")):
            print(p)
        return 0
    if cmd == "clear":
        for mp in sorted(mounts_under(cfg.get("source", "view_dir").rstrip("/")), key=len, reverse=True):
            _run("umount", "-l", mp)
        return 0
    print(__doc__.strip().splitlines()[-1], file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
