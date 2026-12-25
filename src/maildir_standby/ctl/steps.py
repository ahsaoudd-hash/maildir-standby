"""Failover steps. Each step moves one piece of traffic to the standby (up) and back (down).

[failover] steps = services, pmg, nat, cloudflare, command:webmail     (failback runs them in reverse)

Every step keeps what it changed in the shared state dict, so `down` only reverts its own changes and
can be re-run safely after a partial failure.
"""
import json
import shlex
import subprocess
import urllib.request


def run(argv, timeout=180, input_text=None):
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, input=input_text)
        return p.returncode, (p.stdout + p.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)


class Step:
    def __init__(self, ctl, name, opts):
        self.ctl, self.name, self.o = ctl, name, opts

    def state(self):
        return self.ctl.st.setdefault("steps", {}).setdefault(self.name, {})

    def up(self, dry):
        raise NotImplementedError

    def down(self, dry):
        raise NotImplementedError

    def status(self):
        return ""


class Services(Step):
    """Write the FAILOVER flag on the standby (pauses mirror + config sync), start MTA/IMAP there."""

    def up(self, dry):
        svcs = self.o.get("services", "dovecot postfix")
        # a failed raise must not stop a failover: its message shows in the output
        cmd = "date +%%s > %s/FAILOVER && { %s || echo 'UIDs not raised'; } && systemctl start %s && systemctl is-active %s" % (
            self.ctl.cfg.state_dir, self.ctl.bin("msb-raise-uids"), svcs, svcs)
        if dry:
            return True, "would run on standby: " + cmd
        rc, out = self.ctl.on_standby(cmd)
        return rc == 0, out[-200:]

    def down(self, dry):
        return True, "FAILOVER flag is removed after the pushback"


class Pmg(Step):
    """Proxmox Mail Gateway / Postfix relay in front: point its transport at the standby."""

    def ssh(self):
        return ["ssh", "-i", self.o["key"], "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", self.o["host"]]

    def _switch(self, frm, to, dry):
        tfile = self.o.get("transport_file", "/etc/pmg/transport")
        reload_cmd = self.o.get("reload", "pmgconfig sync --restart 1 && postqueue -f")
        cmd = ("cp -n {t} {t}.msb-prefailover; n=$(grep -c -F '{f}' {t}); sed -i 's|{fe}|{to}|' {t} && "
               "{r} && echo changed=$n").format(t=tfile, f=frm, fe=frm.replace("[", r"\[").replace("]", r"\]")
                                                .replace(".", r"\."), to=to, r=reload_cmd)
        if dry:
            return True, "would run on %s: %s" % (self.o["host"], cmd)
        rc, out = run(self.ssh() + [cmd], 300)
        return rc == 0, out[-200:]

    def up(self, dry):
        ok, out = self._switch(self.o["source_target"], self.o["standby_target"], dry)
        if ok and not dry:
            self.state()["on"] = True
        return ok, out

    def down(self, dry):
        if not self.state().get("on") and not dry:
            return True, "not switched"
        ok, out = self._switch(self.o["standby_target"], self.o["source_target"], dry)
        if ok and not dry:
            self.state()["on"] = False
        return ok, out


class Nat(Step):
    """DNAT mail ports of this host's public IP to the standby (standby is a VM/container behind it)."""

    def rules(self):
        ports = self.o.get("ports", "143 993 110 995 465 587").split()
        out = []
        for p in ports:
            out.append(("nat", "PREROUTING", ["-i", self.o["iface"], "-d", self.o["public_ip"], "-p", "tcp",
                                              "--dport", p, "-j", "DNAT", "--to-destination",
                                              "%s:%s" % (self.o["standby_ip"], p), "-m", "comment",
                                              "--comment", "maildir-standby"]))
        out.append(("filter", "FORWARD", ["-d", self.o["standby_ip"], "-m", "conntrack", "--ctstate",
                                          "DNAT", "-j", "ACCEPT", "-m", "comment", "--comment", "maildir-standby"]))
        return out

    def up(self, dry):
        msgs = []
        for table, chain, rule in self.rules():
            if run(["iptables", "-t", table, "-C", chain] + rule)[0] == 0:
                continue
            if dry:
                msgs.append("would add %s %s" % (chain, " ".join(rule)))
                continue
            rc, out = run(["iptables", "-t", table, "-I", chain, "1"] + rule)
            if rc != 0:
                return False, out
        if not dry:
            self.state()["on"] = True
        return True, "; ".join(msgs) or "rules in place"

    def down(self, dry):
        for table, chain, rule in self.rules():
            while not dry and run(["iptables", "-t", table, "-C", chain] + rule)[0] == 0:
                run(["iptables", "-t", table, "-D", chain] + rule)
        if not dry:
            self.state()["on"] = False
        return True, "rules removed" if not dry else "would remove rules"

    def status(self):
        n = sum(run(["iptables", "-t", t, "-C", c] + r)[0] == 0 for t, c, r in self.rules())
        return "%d/%d rules present" % (n, len(self.rules()))


class Cloudflare(Step):
    """Move A records (default mail.<zone>) that point at the source IP to the standby's public IP."""
    API = "https://api.cloudflare.com/client/v4"

    def api(self, method, path, body=None):
        with open(self.o["token_file"]) as f:
            token = f.read().strip()
        req = urllib.request.Request(self.API + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": "Bearer " + token,
                                              "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())

    def zones(self):
        out, page = [], 1
        while True:
            d = self.api("GET", "/zones?per_page=50&page=%d" % page)
            out += d.get("result") or []
            if page >= (d.get("result_info") or {}).get("total_pages", 1):
                return out
            page += 1

    def up(self, dry):
        names = self.o.get("records", "mail").split()
        src, dst = self.o["source_ip"], self.o["standby_ip"]
        moved = self.state().setdefault("moved", [])
        n = 0
        for z in self.zones():
            for label in names:
                fq = "%s.%s" % (label, z["name"])
                recs = self.api("GET", "/zones/%s/dns_records?type=A&name=%s" % (z["id"], fq)).get("result") or []
                for r in recs:
                    if r.get("content") != src:
                        continue
                    n += 1
                    if not dry:
                        self.api("PATCH", "/zones/%s/dns_records/%s" % (z["id"], r["id"]), {"content": dst})
                        moved.append({"zone": z["id"], "id": r["id"], "name": fq})
                        self.ctl.save()
        return True, ("would move" if dry else "moved") + " %d records" % n

    def down(self, dry):
        moved = self.state().get("moved", [])
        back = 0
        for r in list(moved):
            if dry:
                back += 1
                continue
            cur = self.api("GET", "/zones/%s/dns_records/%s" % (r["zone"], r["id"])).get("result") or {}
            if cur.get("content") == self.o["standby_ip"]:
                self.api("PATCH", "/zones/%s/dns_records/%s" % (r["zone"], r["id"]),
                         {"content": self.o["source_ip"]})
                back += 1
            moved.remove(r)
            self.ctl.save()
        return True, ("would revert" if dry else "reverted") + " %d records" % back


class Command(Step):
    """Any provider without a built-in step: [step:NAME] up = ... / down = ... / status = ..."""

    def _do(self, key, dry):
        cmd = self.o.get(key, "")
        if not cmd:
            return True, "no %s command" % key
        if dry:
            return True, "would run: " + cmd
        rc, out = run(["sh", "-c", cmd], 600)
        return rc == 0, out[-200:]

    def up(self, dry):
        return self._do("up", dry)

    def down(self, dry):
        return self._do("down", dry)

    def status(self):
        cmd = self.o.get("status", "")
        return run(["sh", "-c", cmd])[1][-120:] if cmd else ""


KINDS = {"services": Services, "pmg": Pmg, "nat": Nat, "cloudflare": Cloudflare, "command": Command}


def build(ctl, spec):
    """'nat' -> Nat with [step:nat]; 'command:webmail' -> Command with [step:webmail]."""
    kind, _, name = spec.partition(":")
    name = name or kind
    if kind not in KINDS:
        raise SystemExit("unknown step kind %r (known: %s)" % (kind, ", ".join(KINDS)))
    return KINDS[kind](ctl, name, ctl.cfg.section("step:" + name))


def quote(s):
    return shlex.quote(s)
