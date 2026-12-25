# maildir-standby

A warm standby for a Maildir + Dovecot mail server. The standby works with any control panel, or with none.

When the primary server goes down, the standby takes over IMAP, POP3, SMTP submission and webmail. Mail clients notice almost nothing:

- Recent mail is complete.
- Older mail is still listed, with the same subjects, senders, dates and **the same IMAP UIDs**. So Outlook, Thunderbird and phones neither delete their local copies nor download whole mailboxes again.

When the primary is back, everything received or sent on the standby is copied back. The copied mail gets UIDs that never clash with what clients saw during the outage.

[![tests](https://github.com/ahsaoudd-hash/maildir-standby/actions/workflows/tests.yml/badge.svg)](https://github.com/ahsaoudd-hash/maildir-standby/actions/workflows/tests.yml)

**Version 1.0.** Every push runs a full cycle between two machines with real Dovecot, Postfix, OpenSSH and rsync: copy, stubs, failover, receiving and storing mail on the standby, failback. The test checks that no message is lost, duplicated or renumbered. The [Panels](#panels) table says what each adapter was tested with. Whatever you run, do the [drill](docs/install.md#6-drill-before-you-need-it) before you rely on it.

## Why not just ...

| Option | Problem |
|---|---|
| `doveadm sync` / dsync replication | Needs both servers on the same Dovecot setup. A 1:1 copy needs all the disk; dsync cannot keep a rolling "last N days" copy (`-t` panics once the target has mail, and stateful runs try to delete mailboxes). |
| Backup + restore | Hours of downtime while restoring. Clients see new UIDVALIDITY and resync everything. |
| Secondary MX only | Queues incoming mail but users cannot read or send. |
| Rsync the whole mail store | Needs 1:1 disk. A failback would overwrite mail received on the standby. |

## How it works

```
 SOURCE (primary)                                STANDBY
 ┌───────────────────────────┐   ssh (one key,   ┌────────────────────────────────┐
 │ msb-gate  (forced command)│◄── forced cmd) ───│ msb-mirror        every 5 min  │
 │  ├ rsync -ro in msb-view  │                   │ msb-mirror --full hourly       │
 │  ├ msb-manifest           │                   │ msb-sync-config   every 5 min  │
 │  ├ msb-headers            │                   │ Dovecot + MTA (+ webmail)      │
 │  ├ msb-paths              │                   └────────────────────────────────┘
 │  └ msb-import (failback)  │                                ▲
 └───────────────────────────┘                     msb-ctl failover / failback
                                                   (steps: services, MX gateway, NAT, DNS, custom)
```

1. **Manifest.** `msb-manifest` lists every account, the small per-mailbox files (`dovecot-uidlist` and others), and every message, marked *recent* or *old*. It is cheap: a Maildir file name starts with its delivery time, so most files never need a `stat()`.
2. **Mirror.**
   - Recent messages are fetched in full with rsync.
   - Old messages become **stubs**: their original headers (minus `Content-*`), a short note, and the **same file name**, with mode `0400`.
   - The source's `dovecot-uidlist` is copied as well, so Dovecot on the standby hands out the same UIDs.
   - Flag changes and moves from `new/` to `cur/` are applied as renames. Aged-out copies turn into stubs, and deleted mail is deleted.
3. **Config sync.** The adapter tells the standby what to copy, such as MTA and Dovecot config, password files and certificates. Files with `maildir-standby` in the name stay local to the standby.
4. **Failover.** `msb-ctl failover` runs the configured steps in order:
   - Writes a `FAILOVER` flag, which pauses the mirror, and starts the services.
   - Points the gateway or MX relay at the standby.
   - Adds DNAT rules.
   - Moves the DNS records.
   - Runs your own commands.
5. **Failback.** `msb-ctl failback` reverts the steps in reverse order, then waits for DNS to drain. It then runs `msb-pushback`, which sends the failover's mail back as a tar stream. On the source, `msb-import` first raises each mailbox's next UID above what the standby used. It then adds the messages; it **never overwrites and never deletes**. Only after a confirmed import is the flag removed and mirroring resumed.

## Panels

The mirror, stub and pushback core only needs **Maildir (maildir++) + Dovecot**. Panel details live in adapters (`src/maildir_standby/adapters/`):

| Adapter | Covers | Tested |
|---|---|---|
| `hestia` | HestiaCP, VestaCP (Exim + Dovecot) | full drill with the real panel (Ubuntu 24.04, Dovecot 2.3); lab test on every push |
| `dovecot` | Any Dovecot + Maildir server: a path pattern (`/var/vmail/{domain}/{local}/Maildir`), or `doveadm user '*'` for SQL, LDAP or passwd-file userdbs. Meant for hand-built Postfix or Exim servers | not tested end to end |
| `iredmail` | iRedMail with MySQL/MariaDB or PostgreSQL | full drill with the real panel (Ubuntu 24.04, Dovecot 2.3), MariaDB backend; PostgreSQL has unit tests only |
| `ispconfig` | ISPConfig 3 | full drill with the real panel (Ubuntu 24.04, Dovecot 2.3); lab test on every push |
| `cyberpanel` | CyberPanel | full drill with the real panel (Ubuntu 24.04, Dovecot 2.3) |
| `directadmin` | DirectAdmin | end-to-end test with its file layout (Dovecot 2.3 and 2.4) |
| `cpanel` | cPanel & WHM, maildir accounts only | unit tests |

A full drill means: the panel installed with its own installer, accounts made with its own tools, about 2,100 test messages or more, then copy, failover, mail in and out on the standby, failback, and a comparison of every folder, UID and flag. DirectAdmin and cPanel need a licence, so only their file layout was rebuilt. All of this was test mail: do your own drill, and reports are welcome.

The last five export the panel's accounts, so the standby runs plain Dovecot + Postfix without the panel or its database. See [docs/panels.md](docs/panels.md).

**Not supported:** Plesk and mailcow (reasons in [docs/panels.md](docs/panels.md)), mdbox or sdbox storage, Courier IMAP, Cyrus. The design relies on file-per-message Maildir.

Writing an adapter means answering four questions: which accounts exist and where they are; which paths the standby may read; which config to copy; and what to prepare on the standby after copying. See [docs/adapters.md](docs/adapters.md).

## Security model

- **One SSH key from the standby, pinned to the source with a forced command** (`msb-gate`, plus `restrict` and `from=`). The key can:
  - read with rsync, but only inside `msb-view`, a tree of **read-only bind mounts** of mailboxes and mail config. Not `/`, not web files, not `/etc/shadow`.
  - list the manifest and send headers.
  - read the account list with password hashes (`msb-logins`, panel adapters only).
  - import mail. The import only adds files, rejects any path outside a known mailbox, and never touches Trash or Junk.
- Every gate call is logged to syslog with the tag `msb-gate`.
- **The standby holds copies of password hashes and TLS keys.** Treat it like the primary: firewall it, patch it, encrypt its disk if it lives elsewhere.

## Requirements

- Linux, Python ≥ 3.8 (standard library only), rsync with `rrsync` (Ubuntu 24.04 and Debian 12 ship it as `/usr/bin/rrsync`; elsewhere set `MSB_RRSYNC`), OpenSSH. Both servers need root.
- Standby: the same Dovecot major version as the source, and the same MTA family (adapters that export logins always use Postfix). Disk for N days of full mail plus about 10 KB per older message (stubs).
- In `/etc/dovecot/conf.d/99-maildir-standby.conf` on the standby: `maildir_broken_filename_sizes = yes`. Stubs are smaller than the `S=` size in their names.

## Install (outline)

See [docs/install.md](docs/install.md) for the full steps.

```sh
pip install .            # on both machines (or copy src/ and use python -m)
# SOURCE: config, view, gate key
install -m 600 examples/standby.conf /etc/maildir-standby/standby.conf
msb-view refresh
# add the gate line from packaging/authorized_keys.example to /root/.ssh/authorized_keys
# STANDBY: same config file, key, first sync, cron
msb-sync-config && msb-mirror && msb-mirror --full
cp packaging/cron/maildir-standby /etc/cron.d/
# CONTROLLER (standby or its host): try every step without changing anything
msb-ctl status
msb-ctl failover --dry
```

## Lessons that shaped the design

- **Never let both servers accept mail for the same mailboxes at the same time.** Both would hand out the same next UID, and clients hide one of the two messages.
- **A 30-day-only copy is not enough.** Outlook treats missing old mail as deleted, deletes it locally, and then downloads the whole mailbox again after failback. Stubs with the same UIDs fix this.
- **Delete `dovecot.index*` on the standby before every mirror run.** Indexes left from a test make Dovecot assign new UIDs ("expunged message reappeared").
- **The mirror refuses a manifest that shrank sharply** (`min_manifest_ratio`). A truncated listing must never become mass deletion.
- **Keep the pushback before mirroring resumes.** If it fails, the flag stays and mirroring stays paused, so failback can simply be run again.

## License

MIT. See [LICENSE](LICENSE).
