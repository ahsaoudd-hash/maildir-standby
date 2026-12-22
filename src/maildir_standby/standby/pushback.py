"""msb-pushback (STANDBY): after a failover, send the mail the standby received or sent back to the
source, which imports it with msb-import (tar stream over the gate).

First, for every mailbox whose dovecot-uidlist changed during the failover, a 'dovecot-standby-uidnext'
mark carries the standby's next UID: the source raises its own next UID to at least that, so copied-back
mail never reuses a UID the clients already saw on the standby.
Stubs (mode 0400) and skipped folders (Trash, Junk...) are never sent.

usage: msb-pushback <since_epoch>
"""
import io
import os
import stat
import subprocess
import sys
import tarfile
import time

from ..config import Config
from ..maildir import STUB_MODE, boxes_of


def uidnext_of(box, since):
    p = os.path.join(box, "dovecot-uidlist")
    try:
        if os.stat(p).st_mtime < since:
            return None
        with open(p, encoding="utf-8", errors="replace") as f:
            head = f.readline().split()           # "3 V<uidvalidity> N<nextuid> G<guid>"
            n = max([int(t[1:]) for t in head[1:] if t.startswith("N") and t[1:].isdigit()] or [0])
            # Dovecot appends "<uid> ... :<file>" lines for new mail and leaves the header's N behind
            for line in f:
                uid = line.split(" ", 1)[0]
                if uid.isdigit() and int(uid) >= n:
                    n = int(uid) + 1
    except OSError:
        return None
    return n or None


def collect(cfg, since):
    accounts = []
    with open(os.path.join(cfg.state_dir, "accounts.tsv")) as f:
        for line in f:
            accounts.append(line.split("\t", 1)[0])
    marks, files = [], []
    for acc in accounts:
        for box in boxes_of(acc, cfg.skip_folders):
            n = uidnext_of(box, since)
            if n:
                marks.append((box, n))
            for sub in ("cur", "new"):
                try:
                    names = os.listdir(os.path.join(box, sub))
                except OSError:
                    continue
                for name in names:
                    path = os.path.join(box, sub, name)
                    try:
                        st = os.lstat(path)
                    except OSError:
                        continue
                    if stat.S_ISREG(st.st_mode) and st.st_mtime >= since and (st.st_mode & 0o777) != STUB_MODE:
                        files.append((path, st.st_size))
    return marks, files


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        since = int(argv[0])
    except (IndexError, ValueError):
        print("usage: msb-pushback <since_epoch>", file=sys.stderr)
        return 2
    cfg = Config()
    now = time.time()
    if not now - 90 * 86400 < since < now + 86400:
        print("msb-pushback: since must be within the last 90 days", file=sys.stderr)
        return 2
    marks, files = collect(cfg, since)
    if not files and not marks:
        print("nothing to send")
        return 0
    print("sending %d files (%.1f MB) and %d next-UID marks, created since %s" % (
        len(files), sum(s for _, s in files) / 1048576.0, len(marks),
        time.strftime("%Y-%m-%d %H:%M", time.localtime(since))))
    sys.stdout.flush()
    proc = subprocess.Popen(cfg.ssh_base() + ["msb-import"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    gone = 0
    try:
        with tarfile.open(fileobj=proc.stdin, mode="w|") as tf:
            for box, n in marks:
                data = str(n).encode()
                ti = tarfile.TarInfo((box + "/dovecot-standby-uidnext").lstrip("/"))
                ti.size, ti.mtime, ti.mode = len(data), int(time.time()), 0o600
                tf.addfile(ti, io.BytesIO(data))
            for path, _ in files:
                try:
                    tf.add(path, arcname=path.lstrip("/"), recursive=False)
                except FileNotFoundError:
                    gone += 1
    except (BrokenPipeError, tarfile.TarError, OSError) as e:
        print("msb-pushback: stream broken: %s" % e, file=sys.stderr)
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass
    out, err = proc.stdout.read(), proc.stderr.read()
    rc = proc.wait(timeout=3600)
    text = out.decode(errors="replace")
    if rc == 0 and not text.startswith("imported"):
        rc = 3                                    # no summary from the source = not confirmed
    sys.stdout.write(text)
    if gone:
        print("msb-pushback: %d files vanished while sending" % gone, file=sys.stderr)
    if rc != 0:
        print("msb-pushback: rc=%d %s" % (rc, err.decode(errors="replace")[:500]), file=sys.stderr)
    return rc


if __name__ == "__main__":
    sys.exit(main())
