"""Panel-neutral logins: what a plain Dovecot + Postfix standby needs to serve a panel's mailboxes
without the panel or its database (accounts, password hashes, domains, forwards)."""
import re
import sys
from collections import namedtuple

# names = extra login names besides the address
Login = namedtuple("Login", "email hash path uid gid names")

DOMAIN = re.compile(r"[a-z0-9_-]+(\.[a-z0-9_-]+)+")
LOCAL = re.compile(r"[^\s,:;\"'<>|\\/@#%()\x00-\x1f][^\s,:;\"'<>|\\/@%()\x00-\x1f]*")
HASH = re.compile(r"[^\s:]+")
PATH = re.compile(r"/[^\s:%\x00-\x1f]+")
LOCKED = "{CRYPT}!"             # matches no password: mail is delivered, login is refused


def warn(msg):
    print("maildir-standby: " + msg, file=sys.stderr)


def address(s):
    """Normalised local@domain, or None."""
    local, at, domain = s.strip().lower().rpartition("@")
    return "%s@%s" % (local, domain) if at and LOCAL.fullmatch(local) and DOMAIN.fullmatch(domain) else None


def targets(text):
    """The plain addresses in a forward list. Pipes, files, :fail: and similar are left out."""
    out = []
    for part in re.split(r"[,\s]+", text or ""):
        a = address(part)
        if a and a not in out:
            out.append(a)
    return out


def scheme(value):
    """Add Dovecot's {SCHEME} prefix. An empty or suspended ('!...') hash never matches a password."""
    value = (value or "").strip()
    if not value or value[0] in "!*" or not HASH.fullmatch(value):
        return LOCKED
    return value if value.startswith("{") else "{CRYPT}" + value


class MailMap:
    def __init__(self):
        self.logins = {}
        self.domains = set()
        self.aliases = {}               # address or '@domain' (catch-all) -> [addresses]
        self.alias_domains = {}         # alias domain -> real domain

    def add_domain(self, d):
        d = d.strip().lower()
        if DOMAIN.fullmatch(d):
            self.domains.add(d)

    def add_login(self, email, pw, path, uid, gid, names=()):
        a = address(email)
        if not a or not PATH.fullmatch(path) or ".." in path.split("/") or int(uid) < 1 or int(gid) < 1:
            warn("login skipped (unusable address, path or owner): %r" % email)
            return
        good = [n for n in names if n and n.lower() != a and LOCAL.fullmatch(n)]
        self.logins[a] = Login(a, scheme(pw), path, int(uid), int(gid), good)

    def add_alias(self, src, dests, keep=False):
        """Forward src ('@domain' = catch-all). keep: an existing mailbox src also keeps its copy."""
        src = src.strip().lower()
        key = src if src.startswith("@") and DOMAIN.fullmatch(src[1:]) else address(src)
        if not key:
            return
        dests = ([key] if keep and key in self.logins else []) + list(dests)
        cur = self.aliases.setdefault(key, [])
        cur += [d for d in dict.fromkeys(dests) if d not in cur]
        if not cur:
            del self.aliases[key]

    def finish(self):
        """Resolve alias domains and protect mailboxes from their domain's catch-all."""
        for alias, real in sorted(self.alias_domains.items()):
            if not DOMAIN.fullmatch(alias) or real not in self.domains or alias == real:
                continue
            self.domains.add(alias)
            # one entry per address: a wildcard would accept mail for addresses that do not exist
            known = {a for a in self.logins if a.endswith("@" + real)}
            known |= {a for a in self.aliases if a.endswith("@" + real)}
            for a in sorted(known):
                key = a[:-len(real)] + alias
                if key not in self.logins:
                    self.aliases.setdefault(key, self.aliases["@" + real] if a == "@" + real else [a])
        # Postfix looks up '@domain' in the alias map before it looks for a mailbox
        for a in self.logins:
            if "@" + a.split("@")[1] in self.aliases:
                self.aliases.setdefault(a, [a])
        self.logins = {a: v for a, v in self.logins.items() if a.split("@")[1] in self.domains}
        self.aliases = {a: v for a, v in self.aliases.items() if a.split("@")[1] in self.domains}
        return self

    def as_dict(self):
        return {"version": 1, "domains": sorted(self.domains),
                "logins": [self.logins[a]._asdict() for a in sorted(self.logins)],
                "aliases": {a: self.aliases[a] for a in sorted(self.aliases)}}
