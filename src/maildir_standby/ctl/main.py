"""msb-ctl: move mail service between the source and the standby.

usage:
  msb-ctl status              mode, standby freshness, step status
  msb-ctl check               for monitoring: exit 1 and print problems (stale mirror, flag left over...)
  msb-ctl failover [--dry]    standby takes over (steps from [failover] steps, in order)
  msb-ctl failback [--dry] [--force]
                              source takes over again: steps reverted in reverse order, wait for DNS,
                              push the failover's mail back, resume mirroring

Runs on the controller: the standby itself ([ctl] standby = local) or a host that reaches it by ssh.
"""
import fcntl
import json
import os
import socket
import subprocess
import sys
import time

from ..config import Config
from . import steps as S


class Ctl:
    def __init__(self, cfg):
        self.cfg = cfg
        c = cfg.section("ctl")
        self.c = c
        self.state_file = c.get("state_file", os.path.join(cfg.state_dir, "ctl-state.json"))
        self.st = self.load()
        self.steps = [S.build(self, s.strip()) for s in cfg.getlist("failover", "steps")]

    # ---------------------------------------------------------------- state + output
    def load(self):
        try:
            with open(self.state_file) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {"mode": "normal", "since": 0}

    def save(self):
        os.makedirs(os.path.dirname(self.state_file), exist_ok=True)
        with open(self.state_file + ".tmp", "w") as f:
            json.dump(self.st, f, indent=1)
        os.replace(self.state_file + ".tmp", self.state_file)

    def say(self, ok, text):
        line = ("OK   " if ok is True else "FAIL " if ok is False else "     ") + text
        print(line)
        sys.stdout.flush()
        self.lines.append(line)

    def notify(self, title):
        cmd = self.cfg.get("notify", "command", fallback="")
        if cmd:
            S.run(["sh", "-c", cmd], 60, input_text=title + "\n" + "\n".join(self.lines))

    # ---------------------------------------------------------------- standby access
    def on_standby(self, cmd, timeout=3600):
        if self.c.get("standby", "local") == "local":
            return S.run(["sh", "-c", cmd], timeout)
        argv = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15"]
        if self.c.get("standby_key"):
            argv += ["-i", self.c["standby_key"]]
        if self.c.get("standby_known_hosts"):
            argv += ["-o", "UserKnownHostsFile=" + self.c["standby_known_hosts"]]
        return S.run(argv + [self.c["standby"], cmd], timeout)

    def bin(self, name):
        return os.path.join(self.c.get("standby_bin", "/usr/local/bin"), name)

    def source_ready(self):
        for hp in self.c.get("source_ready", "").split():
            host, _, port = hp.rpartition(":")
            try:
                socket.create_connection((host, int(port)), 5).close()
            except OSError:
                return False, hp
        return True, ""

    # ---------------------------------------------------------------- commands
    def status(self):
        self.lines = []
        mode = self.st.get("mode", "normal")
        since = self.st.get("since") or 0
        print("mode: %s%s" % (mode, time.strftime(" (since %Y-%m-%d %H:%M)", time.localtime(since)) if since else ""))
        ok, bad = self.source_ready()
        print("source: %s" % ("reachable" if ok else "NOT reachable (%s)" % bad))
        sd = self.cfg.state_dir
        rc, out = self.on_standby("cd %s && for f in mail.ok full.ok config.ok; do printf '%%s ' $f; "
                                  "cat $f 2>/dev/null || printf 0; echo; done; test -e FAILOVER && echo FAILOVER" % sd, 30)
        now = time.time()
        for line in out.splitlines():
            p = line.split()
            if len(p) == 2 and p[1].isdigit():
                age = (now - int(p[1])) / 60 if int(p[1]) else None
                print("standby %-9s %s" % (p[0], "never" if age is None else "%d min ago" % age))
            elif line.strip() == "FAILOVER":
                print("standby FAILOVER flag: present")
        for s in self.steps:
            st = s.status()
            if st:
                print("step %-12s %s" % (s.name, st))
        return 0

    def check(self):
        problems = []
        sd = self.cfg.state_dir
        rc, out = self.on_standby("cd %s && for f in mail.ok config.ok full.ok; do cat $f 2>/dev/null || printf 0; echo; done; "
                                  "test -e FAILOVER && echo F" % sd, 30)
        vals = out.split()
        now = time.time()
        if rc not in (0, 1) or len(vals) < 3 or "0" in vals[:2]:
            problems.append("standby unreachable or never synced")
        else:
            limits = (("mail mirror", 30), ("config sync", 30), ("full mirror", 180))
            for (label, mx), v in zip(limits, vals):
                if v.isdigit() and (now - int(v)) / 60 > mx:
                    problems.append("%s last ok %d min ago" % (label, (now - int(v)) / 60))
            if "F" in vals and self.st.get("mode") != "failover":
                problems.append("FAILOVER flag on the standby while mode is normal (mirror paused)")
        if self.st.get("mode") == "failover":
            problems.append("in FAILOVER mode since %s" % time.strftime("%Y-%m-%d %H:%M",
                                                                        time.localtime(self.st.get("since", 0))))
        for p in problems:
            print(p)
        return 1 if problems else 0

    def failover(self, dry):
        self.lines = []
        self.say(None, "Failover: source -> standby" + (" (dry run)" if dry else ""))
        if not dry:
            self.st.update(mode="failover", since=int(time.time()))
            self.save()
        for i, s in enumerate(self.steps):
            try:
                ok, msg = s.up(dry)
            except Exception as e:                       # noqa: BLE001
                ok, msg = False, str(e)
            self.say(ok, "%s: %s" % (s.name, msg))
            self.save() if not dry else None
            if not ok and i == 0:
                self.say(False, "first step failed - stopping; run failback --force to undo anything partial")
                self.notify("maildir-standby: FAILOVER FAILED")
                return 1
        self.say(True, "failover %s" % ("checked" if dry else "done"))
        if not dry:
            self.notify("maildir-standby: failover done")
        return 0

    def failback(self, dry, force):
        self.lines = []
        if self.st.get("mode") != "failover" and not force:
            print("not in failover mode - nothing to do (use --force to revert anyway)")
            return 1
        ok, bad = self.source_ready()
        if not ok and not dry:
            print("source not ready (%s) - nothing changed" % bad)
            return 1
        self.say(None, "Failback: standby -> source" + (" (dry run)" if dry else ""))
        for s in reversed(self.steps):
            try:
                ok, msg = s.down(dry)
            except Exception as e:                       # noqa: BLE001
                ok, msg = False, str(e)
            self.say(ok, "%s: %s" % (s.name, msg))
            if not dry:
                self.save()
        drain = int(self.c.get("drain_seconds", "90"))
        if dry:
            self.say(None, "would wait %ds, push mail back, clear the flag, mirror" % drain)
            return 0
        self.say(None, "waiting %ds for DNS/caches to drain" % drain)
        time.sleep(drain)
        since = int(self.st.get("since") or 0) or int(time.time()) - 86400
        rc, out = self.on_standby("%s %d" % (self.bin("msb-pushback"), since))
        for line in out.splitlines()[-5:]:
            self.say(None, "  " + line)
        if rc != 0:
            self.say(False, "pushback failed (rc %d): the failover's mail is NOT on the source yet. "
                            "Mirror stays paused (flag kept); run failback again." % rc)
            self.notify("maildir-standby: FAILBACK INCOMPLETE")
            return 1
        rc, out = self.on_standby("rm -f %s/FAILOVER && %s" % (self.cfg.state_dir, self.bin("msb-mirror")))
        self.say(rc == 0, "mirror resumed" if rc == 0 else "mirror rc=%d %s" % (rc, out[-200:]))
        self.st.update(mode="normal", since=0)
        self.save()
        self.say(True, "failback done")
        self.notify("maildir-standby: failback done")
        return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] not in ("status", "check", "failover", "failback"):
        print(__doc__.strip())
        return 2
    cfg = Config()
    ctl = Ctl(cfg)
    if argv[0] in ("failover", "failback"):
        lock = open("/run/msb-ctl.lock", "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("another msb-ctl run is active")
            return 1
    if argv[0] == "status":
        return ctl.status()
    if argv[0] == "check":
        return ctl.check()
    if argv[0] == "failover":
        return ctl.failover("--dry" in argv)
    return ctl.failback("--dry" in argv, "--force" in argv)


if __name__ == "__main__":
    sys.exit(main())
