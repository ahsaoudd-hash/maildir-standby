# Changelog

## 1.0.1 - 2026-12-25

Tested against real HestiaCP, iRedMail, ISPConfig and CyberPanel servers. That found these faults.

### Fixed
- **Hestia: nobody could send through the standby.** Exim could not read the TLS key, because `Debian-exim` was not in group `mail`. The adapter now adds it.
- **A failover could reuse UIDs.** Mail that reached the source after the last mirror run already had UIDs that the standby did not know, so it gave them out again. `msb-ctl failover` now leaves a gap (`msb-raise-uids`, `[standby] uid_gap`).
- **Compressed mail was unreadable on the standby.** CyberPanel stores messages with Dovecot's zlib plugin. Their stubs lost the headers, and the standalone Dovecot templates could not open recent ones. **If you use a template from `packaging/standalone`, copy it again.** Existing stubs of compressed mail must be rebuilt: delete them (mode 0400) on the standby and run `msb-mirror --full`.
- Install guide: block lists and public DNS resolvers.
- Install guide: `pip install` on Debian 12+ and Ubuntu 23.04+.

## 1.0.0 - 2026-12-22

### Added
- Panel adapters: iRedMail, ISPConfig, CyberPanel, DirectAdmin, cPanel. They export accounts, password hashes, domains and forwards, and the standby serves them with plain Dovecot + Postfix ([docs/panels.md](docs/panels.md)).
- Templates for Dovecot 2.3, Dovecot 2.4 and Postfix in `packaging/standalone/`.
- An end-to-end lab with two containers that runs on every push (`tests/lab`).

### Fixed
- **Failback could reuse UIDs.** `msb-pushback` read the next UID from the header of `dovecot-uidlist`, but Dovecot appends new mail without updating it. The source could then give a new message a UID that clients already knew from the standby.
- The next UID is now also raised in folders with non-ASCII names, and on servers with an `INBOX.` prefix.
- Mail for a mailbox that got its very first message during a failover now comes back (panel adapters).
- `msb-ctl check` always reported "never synced".

## 0.1.0 - 2026-12-20

First public version.
