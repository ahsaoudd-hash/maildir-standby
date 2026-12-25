"""HestiaCP (and VestaCP) adapter.

Hestia layout:
  mailboxes   /home/<user>/mail/<domain>/<local>/            (maildir++)
  passwords   /home/<user>/conf/mail/<domain>/passwd         (dovecot passwd-file, symlinked from /etc/exim4/domains)
  config      /etc/exim4, /etc/dovecot, /usr/local/hestia/ssl
Mail files are owned by the Hestia user (same uid/gid is recreated on the standby).
"""
import glob
import os
import subprocess

from . import Account, Adapter

ROOT = os.environ.get("MSB_ROOT", "")          # test prefix only


class HestiaAdapter(Adapter):
    name = "hestia"

    def home(self):
        return ROOT + "/home"

    def accounts(self):
        out = []
        for dom_dir in sorted(glob.glob(os.path.join(self.home(), "*", "mail", "*"))):
            if not os.path.isdir(dom_dir) or os.path.islink(dom_dir):
                continue
            domain = os.path.basename(dom_dir)
            for e in sorted(os.scandir(dom_dir), key=lambda x: x.name):
                if e.is_dir(follow_symlinks=False):
                    out.append(Account("%s@%s" % (e.name, domain), e.path.replace(os.sep, "/")))
        return out

    def view_paths(self):
        paths = {p.split(":", 1)[-1] for p in self.sync_paths()}
        for d in glob.glob(os.path.join(self.home(), "*", "mail")):
            paths.add(d.replace(os.sep, "/"))
        return sorted(paths)

    def sync_paths(self):
        paths = ["/etc/exim4", "/etc/dovecot", "/usr/local/hestia/ssl",
                 "state:/etc/passwd", "state:/etc/group"]
        if os.path.exists("/etc/ssl/dhparam.pem"):
            paths.append("/etc/ssl/dhparam.pem")
        paths += [p.replace(os.sep, "/") for p in glob.glob(os.path.join(self.home(), "*", "conf", "mail"))]
        return paths

    def sync_excludes(self):
        return ["/etc/dovecot/private/"]

    def doveadm_options(self, account):
        # Hestia mail dirs are group-restricted; doveadm must run with the owner's group
        try:
            import grp
            return ["-o", "mail_access_groups=" + grp.getgrgid(os.stat(account.path).st_gid).gr_name]
        except (ImportError, KeyError, OSError):
            return []

    def prepare_standby(self, state_dir, log):
        """Recreate the Hestia system users with the same uid/gid (names clash -> 'h_' prefix)."""
        users = []
        with open(os.path.join(state_dir, "etc", "passwd")) as f:
            for line in f:
                p = line.rstrip("\n").split(":")
                if len(p) >= 7 and 1000 <= int(p[2]) < 60000 and p[5].startswith("/home/") \
                        and p[5].count("/") == 2:
                    users.append(p)
        groups = {}
        with open(os.path.join(state_dir, "etc", "group")) as f:
            for line in f:
                g = line.split(":")
                if len(g) >= 3:
                    groups[g[2]] = g[0]

        def exists(db, key):
            return subprocess.run(["getent", db, key], capture_output=True).returncode == 0

        for name, _, uid, gid, _, home, _ in users:
            if not exists("group", gid):
                g = groups.get(gid, name)
                if exists("group", g):
                    g = "h_" + g
                subprocess.run(["groupadd", "-g", gid, g], check=False)
            if not exists("passwd", uid):
                n = ("h_" + name) if exists("passwd", name) else name
                subprocess.run(["useradd", "-u", uid, "-g", gid, "-d", home, "-M",
                                "-s", "/usr/sbin/nologin", n], check=False)
            for d in (home + "/mail", home + "/sieve"):
                os.makedirs(d, exist_ok=True)
                os.chown(d, int(uid), int(gid))
        # Hestia's installer puts both daemons in group mail: TLS keys and passwd files are readable by it only.
        # Without this Exim offers STARTTLS but fails it, and nobody can send through the standby.
        for daemon in ("Debian-exim", "dovecot"):
            if exists("passwd", daemon):
                subprocess.run(["usermod", "-aG", "mail", daemon], check=False)
        with open(os.path.join(state_dir, "users"), "w") as f:
            for u in users:
                f.write(":".join(u) + "\n")
        log("hestia: %d users present" % len(users))
