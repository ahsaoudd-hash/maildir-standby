"""msb-gate (SOURCE): the forced command of the standby's ssh key in authorized_keys:

  restrict,command="/usr/local/bin/msb-gate",from="<standby public IP>" ssh-ed25519 AAAA... maildir-standby

Allowed: rsync READ-ONLY inside the view (see msb-view), msb-manifest, msb-headers, msb-paths, msb-logins, msb-import (adds
mail after a failback; never overwrites or deletes), msb-ping. Everything else is refused.
Every call is logged to syslog with the tag msb-gate.
"""
import json
import os
import re
import subprocess
import sys
import syslog

from ..config import Config
from . import view

EMAIL = r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+"
RRSYNC = os.environ.get("MSB_RRSYNC", "/usr/bin/rrsync")


def niced(argv, cls=3):
    return ["nice", "-n", "19", "ionice", "-c%d" % cls] + argv


def main():
    c = os.environ.get("SSH_ORIGINAL_COMMAND", "")
    syslog.openlog("msb-gate")
    syslog.syslog(c[:200])
    cfg = Config()
    me = os.path.dirname(os.path.abspath(sys.argv[0]))

    if c.startswith("rsync --server --sender "):
        view.refresh(cfg, quiet=True)
        os.execvp("nice", niced([RRSYNC, "-ro", cfg.get("source", "view_dir")], cls=2))
    m = re.fullmatch(r"msb-manifest( --all)?( %s)?" % EMAIL, c)
    if m:
        os.execvp("nice", niced([os.path.join(me, "msb-manifest")] + c.split()[1:]))
    if c == "msb-headers":
        os.execvp("nice", niced([os.path.join(me, "msb-headers")]))
    if c == "msb-import":
        os.execvp(os.path.join(me, "msb-import"), [os.path.join(me, "msb-import")])
    if c == "msb-paths":
        from ..adapters import load
        ad = load(cfg)
        for p in ad.sync_paths() + cfg.getlist("sync", "extra_paths"):
            real = p.split(":", 1)[-1]
            if os.path.exists(real):
                print(("+D " if os.path.isdir(real) else "+F ") + p)
        for p in ad.sync_excludes() + cfg.getlist("sync", "exclude"):
            print("-" + p)
        return 0
    if c == "msb-logins":
        from ..adapters import load
        json.dump(load(cfg).logins().as_dict(), sys.stdout)
        return 0
    if c == "msb-ping":
        print("pong")
        return 0
    print("denied", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
