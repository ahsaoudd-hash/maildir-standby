"""cPanel & WHM adapter (Exim + Dovecot, no database). Only accounts stored as maildir: mdbox accounts are
skipped with a warning (cPanel's convert_mdbox_to_maildir converts them).

  domains     /etc/userdomains                                domain: user
  mailboxes   /home/<user>/mail/<domain>/<local>
  passwords   /home/<user>/etc/<domain>/shadow                local:hash:...
  forwards    /etc/valiases/<domain>                          address: address, address
  aliases     /etc/vdomainaliases/<domain>                    domain: real domain
The cPanel user's own default mailbox (/home/<user>/mail) is not covered.
"""
import os

from . import Account, Adapter
from .directadmin import read_lines
from .logins import LOCAL, MailMap, targets, warn

ROOT = os.environ.get("MSB_ROOT", "")          # test prefix only


class CpanelAdapter(Adapter):
    name = "cpanel"
    exports_logins = True

    def _homes(self):
        return {f[0]: ROOT + f[5].rstrip("/") for f in (x.split(":") for x in read_lines(ROOT + "/etc/passwd"))
                if len(f) > 5 and f[5].startswith("/")}

    def _domains(self):
        path = ROOT + "/etc/userdomains"
        if not os.path.exists(path):
            raise SystemExit("[adapter:cpanel] %s not found" % path)
        homes = self._homes()
        for line in read_lines(path):
            domain, _, user = (x.strip() for x in line.partition(":"))
            if domain and domain != "*" and "/" not in domain and user != "nobody" and user in homes:
                yield domain, homes[user]

    def _boxes(self):
        for domain, home in self._domains():
            for line in read_lines("%s/etc/%s/shadow" % (home, domain)):
                f = line.split(":")
                if len(f) < 2 or not LOCAL.fullmatch(f[0]):
                    continue
                path = "%s/mail/%s/%s" % (home, domain, f[0])
                if "mdbox" in " ".join(read_lines(path + "/mailbox_format.cpanel")):
                    warn("%s@%s skipped: mdbox storage is not supported" % (f[0], domain))
                    continue
                yield "%s@%s" % (f[0], domain), f[1], path, home

    def accounts(self):
        return [Account(e, p) for e, _, p, _ in self._boxes()]

    def view_paths(self):
        return sorted({h + "/mail" for _, _, _, h in self._boxes()} | set(self.sync_paths()))

    def logins(self):
        m = MailMap()
        for domain, _ in self._domains():
            m.add_domain(domain)
        for email, pw, path, _ in self._boxes():
            uid, gid = self.owner(path)
            m.add_login(email, pw, path, uid, gid)
        for domain in sorted(m.domains):
            for line in read_lines("%s/etc/valiases/%s" % (ROOT, domain)):
                src, _, dst = line.partition(":")
                m.add_alias("@" + domain if src.strip() == "*" else src, targets(dst), keep=True)
            for line in read_lines("%s/etc/vdomainaliases/%s" % (ROOT, domain)):
                m.alias_domains[domain] = line.partition(":")[2].strip().lower()
        return m.finish()
