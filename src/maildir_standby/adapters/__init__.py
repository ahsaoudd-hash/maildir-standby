"""Panel adapters.

An adapter answers four questions about the SOURCE (primary) mail server:
  1. accounts()     - which mailboxes exist and where their maildir is
  2. view_paths()   - which paths the standby may read (mail + config); everything else stays hidden
  3. sync_paths()   - which config paths the standby copies (passwords, certificates, MTA/IMAP config)
  4. prepare_standby() - what the standby must do after a config copy (e.g. create system users)

The mirror/stub/pushback core never looks at panel details; it only uses these answers.
"""
from collections import namedtuple

Account = namedtuple("Account", "email path")


class Adapter:
    name = "base"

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

    def doveadm_options(self, account):
        """Extra doveadm options needed to open this account's mailbox as root (default: none)."""
        return []

    def prepare_standby(self, state_dir, log):
        """Runs on the standby after the config copy (state_dir holds copies of /etc/passwd, /etc/group)."""
        return None


def load(cfg):
    name = cfg.get("source", "adapter")
    if name == "hestia":
        from .hestia import HestiaAdapter
        return HestiaAdapter(cfg)
    if name == "dovecot":
        from .dovecot import DovecotAdapter
        return DovecotAdapter(cfg)
    raise SystemExit("unknown adapter %r (known: hestia, dovecot)" % name)
