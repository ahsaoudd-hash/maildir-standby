"""Panel adapters.

An adapter answers these questions about the SOURCE (primary) mail server:
  1. accounts()     - which mailboxes exist and where their maildir is
  2. view_paths()   - which paths the standby may read (mail + config); everything else stays hidden
  3. sync_paths()   - which config paths the standby copies (passwords, certificates, MTA/IMAP config)
  4. prepare_standby() - what the standby must do after a config copy (e.g. create system users)
  5. logins()       - optional: accounts, password hashes and forwards for a standby without the panel's database

The mirror/stub/pushback core never looks at panel details; it only uses these answers.
"""
import os
from collections import namedtuple
from importlib import import_module

Account = namedtuple("Account", "email path")


class Adapter:
    name = "base"
    exports_logins = False              # True: logins() works and msb-sync-config writes login files

    def __init__(self, cfg):
        self.cfg = cfg
        self.opts = cfg.section("adapter:" + self.name)

    def accounts(self):
        raise NotImplementedError

    def view_paths(self):
        """Absolute paths (files or dirs) exposed read-only to the standby."""
        return sorted({a.path for a in self.accounts()} | {p.split(":", 1)[-1] for p in self.sync_paths()})

    def sync_paths(self):
        """Config paths copied to the standby, in addition to [sync] extra_paths.
        'state:/etc/passwd' = copy into the standby's state dir only (state_dir/etc/passwd), never over
        the standby's own file."""
        return []

    def sync_excludes(self):
        return []

    def logins(self):
        """A finished logins.MailMap (see adapters/logins.py)."""
        raise NotImplementedError

    @staticmethod
    def owner(path):
        """(uid, gid) of a mailbox. One that never got mail has no directory yet: its nearest existing
        parent decides. A root-owned parent gives (0, 0) = unusable (e.g. the mail disk is not mounted)."""
        while True:
            try:
                st = os.stat(path)
                return (st.st_uid, st.st_gid) if st.st_uid else (0, 0)
            except OSError:
                path = os.path.dirname(path)

    def doveadm_options(self, account):
        """Extra doveadm options needed to open this account's mailbox as root (default: none)."""
        return []

    def prepare_standby(self, state_dir, log):
        """Runs on the standby after the config copy (state_dir holds copies of /etc/passwd, /etc/group)."""
        return None


ADAPTERS = {
    "hestia": "HestiaAdapter",
    "dovecot": "DovecotAdapter",
    "iredmail": "IredmailAdapter",
    "ispconfig": "IspconfigAdapter",
    "cyberpanel": "CyberpanelAdapter",
    "directadmin": "DirectadminAdapter",
    "cpanel": "CpanelAdapter",
}


def load(cfg):
    name = cfg.get("source", "adapter")
    if name not in ADAPTERS:
        raise SystemExit("unknown adapter %r (known: %s)" % (name, ", ".join(ADAPTERS)))
    return getattr(import_module("." + name, __name__), ADAPTERS[name])(cfg)
