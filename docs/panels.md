# Panels

Most panels keep accounts and password hashes in a database, or spread over per-user files. Copying `/etc/dovecot` to the standby is then not enough. These adapters **export logins** instead. The source sends one list (accounts, password hashes, domains, forwards) through the ssh gate, and the standby serves it with plain Dovecot + Postfix. The panel and its database are not needed on the standby.

> `iredmail` (MariaDB), `ispconfig` and `cyberpanel` passed a full failover and failback against the real panel, installed on Ubuntu 24.04 with test accounts. `directadmin` passes the automated lab (`tests/lab`), which rebuilds its files. `cpanel` has unit tests only. Do a drill first and please report the result.

| Adapter | Accounts come from | Mailboxes | Not covered |
|---|---|---|---|
| `iredmail` | `vmail` database (MySQL/MariaDB or PostgreSQL) | `/var/vmail/vmail1/...` | OpenLDAP backend, mailing list posting rules, BCC maps |
| `ispconfig` | `dbispconfig` database | `/var/vmail/<domain>/<user>/Maildir` | Sieve filters, autoresponders, per-service switches (IMAP off = no login at all) |
| `cyberpanel` | `cyberpanel` database | `/home/vmail/<domain>/<user>/Maildir` | Pipe programs |
| `directadmin` | `/etc/virtual` | `/home/<user>/imap/<domain>/<local>/Maildir` | The system user's own mailbox, pipes, vacation messages |
| `cpanel` | `/etc/userdomains`, `/home/<user>/etc/<domain>/shadow`, `/etc/valiases` | `/home/<user>/mail/<domain>/<local>` | mdbox accounts (skipped with a warning), the cPanel user's default mailbox, pipes, filters |

Not supported yet:

- **Plesk**: passwords are stored encrypted with a server key by default, not hashed.
- **mailcow**: runs in Docker and encrypts mail at rest, so header stubs would need its key.

## Setup

**Source.** Set the adapter in `standby.conf`:

```ini
[source]
adapter = ispconfig

[adapter:ispconfig]
# server_id = 1
# defaults_file = /etc/maildir-standby/mysql.cnf
```

The database adapters run the `mysql` client as root. If root has no `~/.my.cnf` or socket login, create a user with `SELECT` only and put it in `defaults_file` (mode 600). For iRedMail on PostgreSQL set `engine = pgsql`.

Check the list before you go on. It contains password hashes, so do not paste it anywhere:

```sh
SSH_ORIGINAL_COMMAND=msb-logins msb-gate | python3 -c 'import json,sys; d=json.load(sys.stdin); print(len(d["logins"]), "accounts,", len(d["domains"]), "domains,", len(d["aliases"]), "forwards")'
```

**Standby.** Whatever MTA the panel uses, the standby runs Postfix:

```sh
apt install postfix dovecot-imapd dovecot-pop3d dovecot-lmtpd
cp packaging/standalone/dovecot-2.3.conf /etc/dovecot/conf.d/98-maildir-standby-logins.conf    # or dovecot-2.4.conf
# add packaging/standalone/postfix-main.cf to /etc/postfix/main.cf; enable submission in master.cf
```

```ini
[standby]
mail_group =

[sync]
# TLS certificates (adjust to your panel); DKIM keys if the standby signs mail itself
extra_paths = /etc/letsencrypt
post_commands =
    doveconf -n >/dev/null && systemctl reload-or-restart dovecot
    postfix check && systemctl reload-or-restart postfix

[step:services]
services = postfix dovecot
```

**Compressed mail.** CyberPanel stores messages compressed (Dovecot's zlib plugin), and other servers may be set up the same way. The templates in `packaging/standalone` let the standby read them. Stubs keep the original headers for gzip and bzip2; for zstd and LZ4 the stub of an old message has a placeholder subject, and recent mail is complete.

**Folder names.** Panels use different namespaces (`Sent` or `INBOX.Sent`). Set the same separator and prefix as the source, or clients see new folders during a failover. `doveconf -n | grep -A8 '^namespace'` on the source shows them. Look for the block with `inbox = yes`; it may have no name. CyberPanel uses separator `.` and prefix `INBOX.`

## Safety

- If the database or a domain list cannot be read, the export stops with an error and the standby keeps its last good files.
- The standby checks every entry again and refuses a list that shrank below `min_manifest_ratio`.
- Suspended accounts still receive mail, but no password matches.
- Forwards to programs, files and `:fail:` are left out. Catch-alls never take mail meant for an existing mailbox.
