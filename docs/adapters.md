# Writing an adapter

An adapter describes the **source** server. Subclass `maildir_standby.adapters.Adapter`:

```python
from maildir_standby.adapters import Account, Adapter

class MyPanelAdapter(Adapter):
    name = "mypanel"                 # options come from [adapter:mypanel] as self.opts

    def accounts(self):
        """Every mailbox: Account(email, maildir path of its INBOX). Called on the source."""
        return [Account("info@example.com", "/var/vmail/example.com/info/Maildir")]

    def sync_paths(self):
        """Config the standby copies. A 'state:' prefix copies the path only into the standby's
        state dir (for example the source's /etc/passwd, which the standby must not overwrite)."""
        return ["/etc/dovecot", "/etc/postfix", "state:/etc/passwd"]

    def sync_excludes(self):
        return ["/etc/dovecot/private/"]

    def doveadm_options(self, account):
        """Extra doveadm options to open a mailbox as root (Hestia needs mail_access_groups)."""
        return []

    def prepare_standby(self, state_dir, log):
        """Runs on the standby after each config copy: create system users, fix ownership..."""
```

If the panel keeps accounts in a database, set `exports_logins = True` and add `logins()`. It returns a finished `MailMap` (see `adapters/logins.py`, and `adapters/cyberpanel.py` for a short example). The standby then needs only plain Dovecot + Postfix.

Register it in `adapters.ADAPTERS` and add a test with a fake tree (see `tests/test_core.py`).

`view_paths()` defaults to every account path plus `sync_paths()`. Override it when one directory covers many accounts (Hestia exposes `/home/*/mail` rather than each mailbox).

## Checklist for a new panel

- Where do maildirs live? Is the layout maildir++ (`.Folder` dirs) or `LAYOUT=fs`? Only maildir++ is supported today.
- Which userdb and passdb does Dovecot use? If it is SQL or LDAP, the standby needs a reachable copy of that database, or a passwd-file export.
- Who owns the mail files (one `vmail` uid, or one uid per panel user)? The mirror keeps numeric ids. `[standby] mail_group` can force a group.
- Does the panel rewrite config on its own, such as cron rebuilds? Those files arrive on every config sync. Keep standby-only overrides in files named `*maildir-standby*`.
