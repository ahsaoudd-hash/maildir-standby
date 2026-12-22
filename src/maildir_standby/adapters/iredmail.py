"""iRedMail adapter, MySQL/MariaDB and PostgreSQL backends (not OpenLDAP).

[adapter:iredmail]
# engine = pgsql          (default mysql; mysql uses root's ~/.my.cnf or defaults_file)
# database = vmail
"""
from . import Account, Adapter
from .logins import MailMap, targets, warn
from .sql import query


class IredmailAdapter(Adapter):
    name = "iredmail"
    exports_logins = True

    def _q(self, sql):
        return query(self.opts, "vmail", sql)

    def _boxes(self):
        # Dovecot opens the lower-cased home (see user_query in iRedMail's dovecot-sql.conf)
        for r in self._q("SELECT username, password, storagebasedirectory, storagenode, maildir, mailboxformat, "
                         "mailboxfolder, active, enableimap, domain FROM mailbox"):
            user, pw, base, node, maildir, fmt, folder, active, imap, domain = r
            if fmt != "maildir":
                warn("%s skipped: %s storage is not supported" % (user, fmt))
                continue
            root = "/".join(p.strip("/") for p in (base, node) if p.strip("/")).lower()
            path = "/%s/%s/%s" % (root, maildir.strip("/").lower(), folder.strip("/") or "Maildir")
            yield user, pw, "/" + root, path, active == "1", imap == "1", domain.lower()

    def accounts(self):
        return [Account(b[0], b[3]) for b in self._boxes()]

    def view_paths(self):
        # storage base + node only: the base directory itself also holds iRedMail's SQL backups
        return sorted({b[2] for b in self._boxes()} | set(self.sync_paths()))

    def logins(self):
        m = MailMap()
        for (d,) in self._q("SELECT domain FROM domain WHERE active=1 AND backupmx=0"):
            m.add_domain(d)
        for user, pw, _, path, active, imap, domain in self._boxes():
            if active and domain in m.domains:
                uid, gid = self.owner(path)
                m.add_login(user, pw if imap else "", path, uid, gid)
        for src, dst in self._q("SELECT address, forwarding FROM forwardings WHERE active=1"):
            m.add_alias(src if "@" in src else "@" + src, targets(dst))
        for a, real in self._q("SELECT alias_domain, target_domain FROM alias_domain WHERE active=1"):
            m.alias_domains[a.lower()] = real.lower()
        return m.finish()
