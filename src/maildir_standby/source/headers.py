"""msb-headers (SOURCE, read-only): read message paths on stdin, stream an uncompressed tar that holds
only their headers. The standby builds stubs of old mail from these without pulling whole messages.

usage: msb-headers < paths.txt > headers.tar
"""
import io
import os
import stat
import sys
import tarfile

from ..adapters import load
from ..config import Config
from ..maildir import read_header
from .paths import PathGuard

MAX_PATHS = 100000


def main():
    cfg = Config()
    guard = PathGuard(load(cfg).accounts(), cfg.skip_folders)
    sent = bad = gone = 0
    try:
        with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as tf:
            for n, line in enumerate(sys.stdin, 1):
                if n > MAX_PATHS:
                    print("msb-headers: path limit %d reached" % MAX_PATHS, file=sys.stderr)
                    break
                path = line.rstrip("\r\n")
                if not guard.message(path) or os.path.realpath(path) != os.path.normpath(os.path.abspath(path)):
                    bad += 1
                    continue
                try:
                    st = os.lstat(path)
                    if not stat.S_ISREG(st.st_mode):
                        bad += 1
                        continue
                    with open(path, "rb") as f:
                        data = read_header(f)
                except OSError:
                    gone += 1
                    continue
                ti = tarfile.TarInfo(path.lstrip("/"))
                ti.size, ti.mtime, ti.mode = len(data), st.st_mtime, 0o600
                tf.addfile(ti, io.BytesIO(data))
                sent += 1
    except (BrokenPipeError, OSError, tarfile.TarError) as e:
        print("msb-headers: stream broken: %s" % e, file=sys.stderr)
        return 1
    print("msb-headers: sent %d, bad path %d, vanished %d" % (sent, bad, gone), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
