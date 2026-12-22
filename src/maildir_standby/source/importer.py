"""msb-import (SOURCE, WRITES): read a tar stream from the standby on stdin and add the messages it
received or sent while it served mail during a failover.

Safe to re-run: it only ADDS message files. It never overwrites, never deletes, and skipped folders
(Trash, Junk...) are never imported. 'dovecot-standby-uidnext' members first raise the mailbox's next
UID above every UID the standby handed out, so IMAP clients never see two messages with one UID.

usage: msb-import < from-standby.tar
"""
import os
import subprocess
import sys
import tarfile

from ..adapters import load
from ..config import Config
from ..maildir import base_name, utf7_decode
from .paths import PathGuard

MAX_MEMBERS = 200000
CHUNK = 262144


def _chown_like(path, st):
    if os.name != "nt" and os.geteuid() == 0:
        os.chown(path, st.st_uid, st.st_gid)


def _already_there(box, base):
    for sub in ("cur", "new"):
        try:
            with os.scandir(os.path.join(box, sub)) as it:
                if any(base_name(e.name) == base for e in it):
                    return True
        except OSError:
            continue
    return False


def _create_account(path, owner):
    """The mailbox got its first mail on the standby: create it here with the owner the adapter gives."""
    uid, gid = owner
    if not uid:
        raise OSError("mailbox does not exist and its owner is unknown")
    missing = []
    while not os.path.isdir(path):
        missing.append(path)
        path = os.path.dirname(path)
    for d in reversed(missing):
        os.mkdir(d, 0o700)
        if os.name != "nt" and os.geteuid() == 0:
            os.chown(d, uid, gid)


def mailbox_name(folder, listed):
    """Dovecot's name of a maildir++ folder dir. listed = `doveadm mailbox list` output: the separator and
    prefix differ per panel ('Sent/2024' or 'INBOX.Sent.2024')."""
    name = utf7_decode(folder[1:])
    for n in listed:
        flat = n.replace("/", ".")
        if flat == name or flat == "INBOX." + name:
            return n
    return name.replace(".", "/")


def _ensure_box(account_dir, folder):
    """Maildir dir for INBOX or a maildir++ folder; a missing folder is created like Dovecot would."""
    st = os.stat(account_dir)
    box = account_dir if not folder else os.path.join(account_dir, folder)
    if not os.path.isdir(box):
        os.mkdir(box, 0o700)
        _chown_like(box, st)
        marker = os.path.join(box, "maildirfolder")
        open(marker, "w").close()
        _chown_like(marker, st)
    for sub in ("cur", "new", "tmp"):
        d = os.path.join(box, sub)
        if not os.path.isdir(d):
            os.mkdir(d, 0o700)
            _chown_like(d, st)
    return box


def _commit(tmp, target):
    """Move tmp to target, never replacing an existing file."""
    if os.path.lexists(target):
        return False
    if os.name == "nt":
        os.rename(tmp, target)
        return True
    try:
        os.link(tmp, target)
    except FileExistsError:
        return False
    os.unlink(tmp)
    return True


class Importer:
    def __init__(self, cfg, accounts, dry_doveadm=False, adapter=None):
        self.adapter = adapter
        self.guard = PathGuard(accounts, cfg.skip_folders)
        self.max_size = cfg.getint("source", "max_import_size_mb") * 1024 * 1024
        self.dry_doveadm = dry_doveadm
        self.listed = {}
        self.seen = {"imported": 0, "exists": 0, "bad path": 0, "uidnext": 0}

    def store(self, tf, m, box, sub, fname):
        if _already_there(box, base_name(fname)):
            return "exists"
        src = tf.extractfile(m)
        if src is None:
            return "bad path"
        tmp = os.path.join(box, "tmp", "%s.import.%d" % (fname, os.getpid()))
        target = os.path.join(box, sub, fname)
        try:
            with open(tmp, "wb") as f:
                while True:
                    b = src.read(CHUNK)
                    if not b:
                        break
                    f.write(b)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, 0o600)
            _chown_like(tmp, os.stat(box))
            if not _commit(tmp, target):
                return "exists"
        finally:
            if os.path.lexists(tmp):
                os.unlink(tmp)
        os.utime(target, (m.mtime, m.mtime))
        return "imported"

    def raise_uidnext(self, tf, m, acc, folder):
        data = tf.extractfile(m).read(32).strip()
        if not data.isdigit() or not 0 < int(data) < 2 ** 31:
            return "bad path"
        self.seen["uidnext"] += 1
        if self.dry_doveadm:
            return None
        extra = self.adapter.doveadm_options(acc) if self.adapter else []
        mailbox = "INBOX"
        if folder:
            if acc.email not in self.listed:
                p = subprocess.run(["doveadm"] + extra + ["mailbox", "list", "-u", acc.email],
                                   capture_output=True, text=True, encoding="utf-8")
                self.listed[acc.email] = p.stdout.splitlines()
            mailbox = mailbox_name(folder, self.listed[acc.email])
        r = subprocess.run(["doveadm"] + extra + ["mailbox", "update", "-u", acc.email, "--min-next-uid",
                            data.decode(), mailbox], capture_output=True, text=True)
        if r.returncode != 0:
            print("msb-import: uidnext %s %s: %s" % (acc.email, mailbox, r.stderr.strip()[:200]),
                  file=sys.stderr)
        return None

    def handle(self, tf, m):
        path = "/" + m.name.lstrip("/")
        if not m.isreg():
            return "bad path"
        if m.size < 64:
            mark = self.guard.uidnext_mark(path)
            if mark:
                return self.raise_uidnext(tf, m, *mark)
        hit = self.guard.message(path)
        if not hit or m.size > self.max_size:
            return "bad path"
        acc, folder, sub, fname = hit
        try:
            if not os.path.isdir(acc.path) and self.adapter and self.adapter.exports_logins:
                _create_account(acc.path, self.adapter.owner(acc.path))
            return self.store(tf, m, _ensure_box(acc.path, folder), sub, fname)
        except OSError as e:
            print("msb-import: %s: %s" % (path, e), file=sys.stderr)
            return "bad path"

    def run(self, stream):
        broken = False
        try:
            with tarfile.open(fileobj=stream, mode="r|") as tf:
                for n, m in enumerate(tf, 1):
                    if n > MAX_MEMBERS:
                        print("msb-import: member limit reached", file=sys.stderr)
                        break
                    key = self.handle(tf, m)
                    if key:
                        self.seen[key] += 1
        except (tarfile.TarError, EOFError) as e:
            broken = True
            print("msb-import: broken tar stream: %s" % e, file=sys.stderr)
        s = self.seen
        print("imported %d, exists %d, bad path %d, uidnext raised in %d mailboxes"
              % (s["imported"], s["exists"], s["bad path"], s["uidnext"]))
        return 1 if broken else 0


def main():
    cfg = Config()
    ad = load(cfg)
    return Importer(cfg, ad.accounts(), adapter=ad).run(sys.stdin.buffer)


if __name__ == "__main__":
    sys.exit(main())
