"""Login files for a standby that runs plain Dovecot + Postfix (STANDBY side of adapters with logins()).

Written to <state_dir>/logins, only when something changed:
  users               Dovecot passwd-file (passdb + userdb)
  virtual_domains     Postfix texthash tables
  virtual_mailboxes
  virtual_aliases
The data is checked again here, and a list that shrank sharply is refused, like the mail manifest.
"""
import json
import os
import re
import subprocess

from ..adapters.logins import DOMAIN, HASH, LOCAL, PATH, address

FILES = ("users", "virtual_domains", "virtual_mailboxes", "virtual_aliases")


def dovecot_24():
    try:
        v = subprocess.run(["dovecot", "--version"], capture_output=True, text=True).stdout
    except OSError:
        return False
    m = re.match(r"(\d+)\.(\d+)", v)
    return bool(m) and (int(m.group(1)), int(m.group(2))) >= (2, 4)


def render(data, v24=False):
    """{file name: text}. Raises ValueError on anything that could break out of a line."""
    if data["version"] != 1:
        raise ValueError("unknown login list version %r" % data["version"])

    def need(ok, what):
        if not ok:
            raise ValueError("bad entry in login list: %r" % (what,))

    users, boxes = [], []
    for d in data["domains"]:
        need(DOMAIN.fullmatch(d), d)
    for u in data["logins"]:
        email, path, uid, gid = u["email"], u["path"], int(u["uid"]), int(u["gid"])
        need(address(email) == email and uid > 0 and gid > 0, email)
        need(HASH.fullmatch(u["hash"]) and u["hash"].startswith("{"), email)
        need(PATH.fullmatch(path) and ".." not in path.split("/"), path)
        home = path[:-len("/Maildir")] if path.endswith("/Maildir") else path
        # 2.4: Debian's default config points INBOX at /var/mail, so it is set per user as well
        mail = ("userdb_mail_driver=maildir userdb_mail_path={0} userdb_mail_inbox_path={0}".format(path) if v24
                else "userdb_mail=maildir:" + path)
        users.append("%s:%s:%d:%d::%s::%s" % (email, u["hash"], uid, gid, home, mail))
        for n in u["names"]:
            need(LOCAL.fullmatch(n), n)
            users.append("%s:%s::::::user=%s" % (n, u["hash"], email))
        boxes.append(email + " OK")
    aliases = []
    for src, dst in data["aliases"].items():
        need(address(src) == src or (src[:1] == "@" and DOMAIN.fullmatch(src[1:])), src)
        need(dst and all(address(d) == d for d in dst), src)
        aliases.append("%s %s" % (src, ", ".join(dst)))
    texts = (users, [d + " OK" for d in data["domains"]], boxes, aliases)
    return {f: "".join(line + "\n" for line in t) for f, t in zip(FILES, texts)}


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return None


def write(cfg, files):
    """Replace changed files atomically; returns the names that changed."""
    d = os.path.join(cfg.state_dir, "logins")
    old = _read(os.path.join(d, "virtual_mailboxes")) or ""
    before, after = old.count("\n"), files["virtual_mailboxes"].count("\n")
    if not after or after < before * cfg.getfloat("standby", "min_manifest_ratio"):
        raise RuntimeError("login list shrank from %d to %d accounts" % (before, after))
    os.makedirs(d, mode=0o750, exist_ok=True)
    gid = -1
    if os.name != "nt" and os.geteuid() == 0:
        import grp
        gid = grp.getgrnam("dovecot").gr_gid        # Dovecot's auth process reads the users file
        os.chown(d, 0, gid)
        os.chmod(d, 0o750)
    changed = []
    for name, text in files.items():
        path = os.path.join(d, name)
        if _read(path) == text:
            continue
        fd = os.open(path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        if gid >= 0:
            os.chown(path + ".tmp", 0, gid)
        os.replace(path + ".tmp", path)
        changed.append(name)
    return changed


def sync(cfg, dry=False):
    r = subprocess.run(cfg.ssh_base() + ["msb-logins"], capture_output=True, text=True, encoding="utf-8",
                       timeout=300, stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise RuntimeError("msb-logins rc=%d %s" % (r.returncode, r.stderr.strip()[:200]))
    data = json.loads(r.stdout)
    files = render(data, dovecot_24())
    changed = [] if dry else write(cfg, files)
    return "%d accounts, %d forwards%s" % (len(data["logins"]), len(data["aliases"]),
                                         ", updated: " + ", ".join(changed) if changed else "")
