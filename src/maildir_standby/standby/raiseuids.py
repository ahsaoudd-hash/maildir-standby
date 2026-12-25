"""msb-raise-uids (STANDBY): leave a gap in every mailbox's UIDs when a failover starts.

The last mirror run is up to a few minutes old. Mail that reached the source after it already has a UID
there, and clients may have seen it. Without a gap the standby would give the same UID to its first new
message, and a client that knows the number hides one of the two. msb-ctl failover runs this before the
services start; the mirror's next run after the failback brings the source's own numbers back.

usage: msb-raise-uids [gap]        (default: [standby] uid_gap)
"""
import os
import sys
import time

from ..config import Config
from ..maildir import boxes_of, log


def raise_box(box, gap):
    path = os.path.join(box, "dovecot-uidlist")
    try:
        st = os.stat(path)
        with open(path, "rb") as f:
            head, _, rest = f.read().partition(b"\n")
    except OSError:
        return False                                  # never opened on the source: no UIDs to clash with
    fields = head.split(b" ")                         # 3 V<uidvalidity> N<nextuid> G<guid>
    at = [i for i, t in enumerate(fields) if i and t[:1] == b"N" and t[1:].isdigit()]
    if fields[0] != b"3" or not at:
        return False
    n = int(fields[at[0]][1:])
    for line in rest.split(b"\n"):                    # the header can lag behind the lines
        uid = line.split(b" ", 1)[0]
        if uid.isdigit():
            n = max(n, int(uid) + 1)
    fields[at[0]] = b"N%d" % (n + gap)
    tmp = path + ".msb"
    with open(tmp, "wb") as f:
        f.write(b" ".join(fields) + b"\n" + rest)
    os.chmod(tmp, st.st_mode & 0o777)
    if hasattr(os, "chown"):
        os.chown(tmp, st.st_uid, st.st_gid)
    # an old time: msb-pushback reports only mailboxes used during the failover, and rsync still sees a change
    os.utime(tmp, (st.st_mtime - 1, st.st_mtime - 1))
    os.replace(tmp, path)
    for e in os.scandir(box):                         # Dovecot rebuilds these from dovecot-uidlist
        if e.name.startswith("dovecot.index") and e.is_file():
            os.unlink(e.path)
    return True


def wait_for_mirror(seconds):
    """A mirror run that started before the FAILOVER flag would copy the old numbers back."""
    import fcntl
    lock = open("/run/msb-mirror.lock", "w")
    end = time.time() + seconds
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return lock
        except OSError:
            if time.time() > end:
                return None
            time.sleep(1)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    cfg = Config()
    gap = int(argv[0]) if argv else cfg.getint("standby", "uid_gap")
    lock = wait_for_mirror(120)
    done = failed = 0
    with open(os.path.join(cfg.state_dir, "accounts.tsv")) as f:
        accounts = [line.split("\t", 1)[0] for line in f]
    for acc in accounts:
        for box in boxes_of(acc, cfg.skip_folders):
            try:
                done += raise_box(box, gap)
            except OSError as e:
                failed += 1
                log(cfg, "raise-uids failed %s: %s" % (box, e))
    print("next UID raised by %d in %d mailboxes%s%s" % (
        gap, done, ", %d failed" % failed if failed else "", "" if lock else " (a mirror run was still active)"))
    return 1 if failed or not lock else 0


if __name__ == "__main__":
    sys.exit(main())
