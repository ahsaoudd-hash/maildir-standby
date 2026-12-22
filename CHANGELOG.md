# Changelog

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
