"""DirectAdmin adapter (Exim + Dovecot, no database).

  domains     /etc/virtual/domainowners                       domain: user
  mailboxes   /home/<user>/imap/<domain>/<local>/Maildir
  passwords   /etc/virtual/<domain>/passwd                    local:hash:uid:gid::home:shell
  forwards    /etc/virtual/<domain>/aliases                   local: address, address
  pointers    /etc/virtual/<alias domain> -> <domain>         (symlink)
The system user's own mailbox (/home/<user>/Maildir, password in /etc/shadow) is not covered.
"""
import os

from . import Account, Adapter
from .logins import LOCAL, MailMap, targets

ROOT = os.environ.get("MSB_ROOT", "")          # test prefix only


def read_lines(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return [x.strip() for x in f if x.strip() and not x.startswith("#")]
    except FileNotFoundError:
        return []


class DirectadminAdapter(Adapter):
    name = "directadmin"
    exports_logins = True

    def _domains(self):
        path = ROOT + "/etc/virtual/domainowners"
        if not os.path.exists(path):
            raise SystemExit("[adapter:directadmin] %s not found" % path)
        for line in read_lines(path):
            domain, _, user = (x.strip() for x in line.partition(":"))
            if domain and user and "/" not in domain + user:
                yield domain, user

    def _boxes(self):
        for domain, user in self._domains():
            vdir = "%s/etc/virtual/%s" % (ROOT, domain)
            if os.path.islink(vdir):
                continue
            for line in read_lines(vdir + "/passwd"):
                f = line.split(":")
                if len(f) < 2 or not LOCAL.fullmatch(f[0]):
                    continue
                path = "%s/home/%s/imap/%s/%s/Maildir" % (ROOT, user, domain, f[0])
                if len(f) > 5 and "/imap/" in f[5] and f[5].startswith("/"):
                    path = ROOT + f[5].rstrip("/") + "/Maildir"          # mail on another partition
                yield domain, "%s@%s" % (f[0], domain), f[1], path

    def accounts(self):
        return [Account(e, p) for _, e, _, p in self._boxes()]

    def view_paths(self):
        out = set(self.sync_paths())
        for a in self.accounts():
            out.add(a.path[:a.path.index("/imap/") + 5])
        return sorted(out)

    def logins(self):
        m = MailMap()
        for domain, _ in self._domains():
            vdir = "%s/etc/virtual/%s" % (ROOT, domain)
            if not os.path.islink(vdir):
                m.add_domain(domain)
        for e in os.scandir(ROOT + "/etc/virtual"):
            if e.is_symlink() and e.is_dir():
                m.alias_domains[e.name.lower()] = os.path.basename(os.path.realpath(e.path)).lower()
        for _, email, pw, path in self._boxes():
            uid, gid = self.owner(path)
            m.add_login(email, pw, path, uid, gid)
        for domain in sorted(m.domains):
            for line in read_lines("%s/etc/virtual/%s/aliases" % (ROOT, domain)):
                local, _, dst = line.partition(":")
                local = local.strip()
                m.add_alias("@" + domain if local == "*" else "%s@%s" % (local, domain), targets(dst), keep=True)
        return m.finish()
