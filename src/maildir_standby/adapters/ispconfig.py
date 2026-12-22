"""ISPConfig 3 adapter (Postfix + Dovecot, MySQL/MariaDB).

[adapter:ispconfig]
# database = dbispconfig
# server_id = 1           (needed only when the database describes several mail servers)
# defaults_file = /etc/maildir-standby/mysql.cnf     (default: root's ~/.my.cnf)
"""
import posixpath

from . import Account, Adapter
from .logins import MailMap, targets, warn
from .sql import query


class IspconfigAdapter(Adapter):
    name = "ispconfig"
    exports_logins = True

    def _q(self, sql):
        return query(self.opts, "dbispconfig", sql)

    def _server(self):
        sid = self.opts.get("server_id", "")
        if sid:
            return int(sid)
        ids = [r[0] for r in self._q("SELECT DISTINCT server_id FROM mail_user")]
        if len(ids) > 1:
            raise SystemExit("[adapter:ispconfig] several mail servers (%s): set server_id" % ", ".join(ids))
        return int(ids[0]) if ids else 0

    def _boxes(self, sid):
        for r in self._q("SELECT email, login, password, maildir, maildir_format, uid, gid, cc, postfix, "
                         "disabledeliver, disableimap, disablesmtp FROM mail_user WHERE server_id=%d" % sid):
            if r[4] != "maildir":
                warn("%s skipped: %s storage is not supported" % (r[0], r[4]))
                continue
            r[3] = posixpath.normpath(r[3]) + "/Maildir"
            yield r

    def accounts(self):
        return [Account(r[0], r[3]) for r in self._boxes(self._server())]

    def view_paths(self):
        # <vmail>/<domain>
        return sorted({posixpath.dirname(posixpath.dirname(a.path)) for a in self.accounts()}
                      | set(self.sync_paths()))

    def logins(self):
        m, sid = MailMap(), self._server()
        for (d,) in self._q("SELECT domain FROM mail_domain WHERE active='y' AND server_id=%d" % sid):
            m.add_domain(d)
        for email, login, pw, path, _, uid, gid, cc, postfix, nodeliver, noimap, nosmtp in self._boxes(sid):
            m.add_login(email, "" if noimap == "y" else pw, path, uid, gid, [login])
            copies = targets(cc) if nosmtp != "y" else []
            if nodeliver == "y" or postfix != "y":
                m.add_alias(email, copies)
            elif copies:
                m.add_alias(email, copies, keep=True)
        for src, dst, kind in self._q("SELECT source, destination, type FROM mail_forwarding "
                                      "WHERE active='y' AND server_id=%d" % sid):
            if kind == "aliasdomain":
                m.alias_domains[src.lstrip("@").lower()] = dst.strip().lstrip("@").lower()
            else:
                m.add_alias(src, targets(dst), keep=True)
        return m.finish()
