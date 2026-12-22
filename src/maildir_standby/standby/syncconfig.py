"""msb-sync-config (STANDBY): copy the source's mail configuration (MTA, Dovecot, passwords, certificates)
so the standby accepts the same logins and serves the same domains. Safe to run repeatedly.

The source decides WHAT is copied (gate command msb-paths = adapter paths + [sync] extra_paths).
Files whose name contains 'maildir-standby' are standby-local overrides: never overwritten or deleted.
After the copy the adapter prepares the standby (e.g. Hestia: recreate system users with the same uids),
login files are written for adapters that export logins (see standby/logins.py),
then [sync] post_commands run (validate + reload). Skipped while the FAILOVER flag exists.

usage: msb-sync-config [--dry]
"""
import fcntl
import os
import subprocess
import sys
import time

from ..adapters import load
from ..config import Config
from ..maildir import log as _log
from . import logins

DEFAULT_POST = "doveconf -n >/dev/null && systemctl reload-or-restart dovecot"


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    dry = "--dry" in argv
    cfg = Config()
    log = lambda m: _log(cfg, m)                    # noqa: E731
    st = cfg.state_dir
    os.makedirs(os.path.join(st, "etc"), exist_ok=True)
    if os.path.exists(os.path.join(st, "FAILOVER")):
        return 0
    lock = open("/run/msb-sync-config.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return 0
    r = subprocess.run(cfg.ssh_base() + ["msb-paths"], capture_output=True, text=True, timeout=120,
                       stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        log("config sync FAILED: msb-paths rc=%d %s" % (r.returncode, r.stderr.strip()[:200]))
        return 1
    paths = [(l[1], l[3:]) for l in r.stdout.splitlines() if l[:3] in ("+D ", "+F ")]
    excludes = [l[1:] for l in r.stdout.splitlines() if l.startswith("-")]
    base = ["rsync", "-a", "--numeric-ids", "--delete", "-e", cfg.ssh_e(), "--exclude=*maildir-standby*"]
    if dry:
        base.append("--dry-run")
    failed = 0
    for kind, spec in paths:
        state_only = spec.startswith("state:")
        src = spec.split(":", 1)[1] if state_only else spec
        if not src.startswith("/") or ".." in src.split("/"):
            continue
        is_dir = kind == "D"
        dst = os.path.join(st, src.lstrip("/")) if state_only else src
        ex = []
        for e in excludes:                          # rsync excludes are relative to the transfer root
            if e.startswith(src.rstrip("/") + "/"):
                ex.append("--exclude=/" + e[len(src.rstrip("/")) + 1:])
        os.makedirs(os.path.dirname(dst.rstrip("/")) or "/", exist_ok=True)
        if is_dir:
            argv_ = base + ex + [cfg.source_dest() + ":" + src.rstrip("/") + "/", dst.rstrip("/") + "/"]
        else:
            argv_ = [a for a in base if a != "--delete"] + [cfg.source_dest() + ":" + src, dst]
        p = subprocess.run(argv_, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        if p.returncode not in (0, 23, 24):
            failed += 1
            log("config sync: %s rc=%d %s" % (src, p.returncode, p.stderr.strip()[:200]))
    adapter = load(cfg)
    if adapter.exports_logins:
        try:
            log("logins: " + logins.sync(cfg, dry))
        except (RuntimeError, ValueError, KeyError, TypeError, OSError, subprocess.TimeoutExpired) as e:
            failed += 1
            log("config sync: logins kept as they were: %s" % e)
    if dry:
        print("dry run: %d paths, %d failed" % (len(paths), failed))
        return 0
    adapter.prepare_standby(st, log)
    posts = cfg.getlist("sync", "post_commands", sep="\n") or [DEFAULT_POST]
    for cmd in posts:
        p = subprocess.run(cmd, shell=True, capture_output=True, text=True)
        if p.returncode != 0:
            failed += 1
            log("config sync: post command failed: %s: %s" % (cmd, (p.stderr or p.stdout).strip()[:200]))
    if failed:
        log("config sync finished with %d errors" % failed)
        return 1
    with open(os.path.join(st, "config.ok"), "w") as f:
        f.write(str(int(time.time())))
    log("config sync ok (%d paths)" % len(paths))
    return 0


if __name__ == "__main__":
    sys.exit(main())
