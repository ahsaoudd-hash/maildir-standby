"""CyberPanel adapter (Postfix + Dovecot, MySQL/MariaDB).

[adapter:cyberpanel]
# database = cyberpanel
# defaults_file = /etc/maildir-standby/mysql.cnf     (default: root's ~/.my.cnf)
"""
import posixpath

from . import Account, Adapter
from .logins import MailMap, address, targets, warn
from .sql import query

VMAIL = "/home/vmail"


class CyberpanelAdapter(Adapter):
    name = "cyberpanel"
    exports_logins = True

    def _q(self, sql):
        return query(self.opts, "cyberpanel", sql)

    def _boxes(self):
        for email, pw, mail in self._q("SELECT email, password, mail FROM e_users"):
            kind, _, path = mail.partition(":")
            if kind != "maildir" or not path.startswith("/"):
                warn("%s skipped: unsupported mail location %r" % (email, mail))
                continue
            yield email, pw, posixpath.normpath(path.split(":")[0])

    def accounts(self):
        return [Account(e, p) for e, _, p in self._boxes()]

    def view_paths(self):
        out = set(self.sync_paths())
        for email, _, path in self._boxes():
            top = "%s/%s" % (VMAIL, email.rpartition("@")[2])
            out.add(top if path.startswith(top + "/") else path)
        return sorted(out)

    def logins(self):
        m = MailMap()
        for (d,) in self._q("SELECT domain FROM e_domains"):
            m.add_domain(d)
        for email, pw, path in self._boxes():
            uid, gid = self.owner(path)
            m.add_login(email, pw, path, uid, gid)
        for src, dst in self._q("SELECT source, destination FROM e_forwardings"):
            m.add_alias(src, targets(dst))
        if self._q("SHOW TABLES LIKE 'e_catchall'"):            # newer versions only
            for d, dst in self._q("SELECT domain_id, destination FROM e_catchall WHERE enabled=1"):
                if address(dst):
                    m.add_alias("@" + d, [address(dst)])
        return m.finish()
