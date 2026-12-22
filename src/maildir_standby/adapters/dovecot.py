"""Generic adapter for any Dovecot + Maildir server (Postfix or Exim, hand-built servers...).
Panels with their own adapter (iRedMail, ISPConfig...) are better served by it.

[adapter:dovecot]
# how to find the mailboxes - either a path pattern ...
maildir_glob = /var/vmail/{domain}/{local}/Maildir
# ... or ask Dovecot (works with any userdb that can list users: passwd-file, SQL, LDAP):
# list = doveadm
# maildir_suffix = /Maildir            (appended to the user's home from `doveadm user -f home`)
config_paths = /etc/dovecot, /etc/postfix
config_excludes = /etc/dovecot/private/
"""
import glob
import json
import os
import re
import subprocess
import time

from . import Account, Adapter

CACHE = "/run/maildir-standby-accounts.json"
CACHE_TTL = 600


class DovecotAdapter(Adapter):
    name = "dovecot"

    def _glob_accounts(self):
        pat = self.opts.get("maildir_glob", "")
        if "{local}" not in pat or "{domain}" not in pat:
            raise SystemExit("[adapter:dovecot] maildir_glob needs {domain} and {local}")
        rx = re.compile("^" + re.escape(pat).replace(r"\{domain\}", r"(?P<domain>[^/]+)")
                        .replace(r"\{local\}", r"(?P<local>[^/]+)") + "$")
        out = []
        for p in sorted(glob.glob(pat.replace("{domain}", "*").replace("{local}", "*"))):
            p = p.replace(os.sep, "/")
            m = rx.match(p)
            if m and os.path.isdir(p):
                out.append(Account("%s@%s" % (m.group("local"), m.group("domain")), p))
        return out

    def _doveadm_accounts(self):
        try:
            st = os.stat(CACHE)
            if time.time() - st.st_mtime < CACHE_TTL:
                with open(CACHE) as f:
                    return [Account(*a) for a in json.load(f)]
        except (OSError, ValueError):
            pass
        suffix = self.opts.get("maildir_suffix", "/Maildir")
        r = subprocess.run(["doveadm", "user", "*"], capture_output=True, text=True, timeout=300)
        out = []
        for user in sorted(set(r.stdout.split())):
            h = subprocess.run(["doveadm", "user", "-f", "home", user], capture_output=True, text=True)
            home = h.stdout.strip()
            if h.returncode == 0 and home.startswith("/") and os.path.isdir(home + suffix):
                out.append(Account(user, (home + suffix).rstrip("/")))
        try:
            with open(CACHE + ".tmp", "w") as f:
                json.dump(out, f)
            os.replace(CACHE + ".tmp", CACHE)
        except OSError:
            pass
        return out

    def accounts(self):
        if self.opts.get("list", "glob") == "doveadm":
            return self._doveadm_accounts()
        return self._glob_accounts()

    def sync_paths(self):
        return [p.strip() for p in self.opts.get("config_paths", "/etc/dovecot").split(",") if p.strip()]

    def sync_excludes(self):
        return [p.strip() for p in self.opts.get("config_excludes", "/etc/dovecot/private/").split(",")
                if p.strip()]
