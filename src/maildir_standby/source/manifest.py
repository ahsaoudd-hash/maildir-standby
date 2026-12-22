"""msb-manifest (SOURCE, read-only): list what the standby should hold.

Output, one tab-separated record per line:
  A <account dir> <email> <uid> <gid>     every account (so the standby can create empty ones)
  S <path>                                small per-mailbox files (uidlist, keywords, subscriptions...)
  R <path>                                message received within the last N days (full copy)
  O <path>                                older message (stub)                      -- only with --all
Cheap: directory reads; stat() only when the maildir name's timestamp is inside the window
(a maildir name starts with its delivery time, which is never later than the file's mtime).

usage: msb-manifest [--all] [user@domain]
"""
import os
import sys
import time

from ..adapters import load
from ..config import Config
from ..maildir import SMALL_FILES, boxes_of, saved_before


def scan_box(box, since, full, w):
    for f in SMALL_FILES:
        p = box + "/" + f
        if os.path.isfile(p):
            w("S\t%s\n" % p)
    for sub in ("cur", "new"):
        d = box + "/" + sub
        try:
            it = os.scandir(d)
        except OSError:
            continue
        with it:
            for e in it:
                old = saved_before(e.name, since)
                if old is True:
                    if full:
                        w("O\t%s/%s\n" % (d, e.name))
                    continue
                try:
                    recent = e.stat(follow_symlinks=False).st_mtime >= since
                except OSError:
                    continue
                if recent:
                    w("R\t%s/%s\n" % (d, e.name))
                elif full:
                    w("O\t%s/%s\n" % (d, e.name))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    full = "--all" in argv
    only = [a for a in argv if not a.startswith("--")]
    only = only[0].lower() if only else None
    cfg = Config()
    since = time.time() - cfg.days * 86400
    skip = cfg.skip_folders
    w = sys.stdout.write
    adapter = load(cfg)
    for acc in adapter.accounts():
        if only and acc.email.lower() != only:
            continue
        try:
            st = os.stat(acc.path)
        except OSError:
            # a new mailbox without mail: the standby must know it, or its mail is lost at failback
            uid, gid = adapter.owner(acc.path) if adapter.exports_logins else (0, 0)
            if uid:
                w("A\t%s\t%s\t%d\t%d\n" % (acc.path, acc.email, uid, gid))
            continue
        w("A\t%s\t%s\t%d\t%d\n" % (acc.path, acc.email, st.st_uid, st.st_gid))
        for box in boxes_of(acc.path, skip):
            scan_box(box.replace(os.sep, "/"), since, full, w)
    return 0


if __name__ == "__main__":
    sys.exit(main())
