# Install

These steps use the names *source* (the primary mail server) and *standby*. The *controller* runs `msb-ctl`. It can be the standby itself, or the host the standby VM runs on.

## 0. Plan

- **Network.** Pick how traffic reaches the standby during a failover: DNS records moved (`cloudflare` step or a `command` step for your provider), DNAT on a host in front of it (`nat` step), or a mail gateway or relay that switches its transport (`pmg` step).
- **MX.** If your MX points straight at the source, add the standby as a lower-priority MX, or move MX in the DNS step. With a filtering gateway in front, only its transport moves.
- **Outgoing mail.** The standby's IP must be allowed to send. Copy the source's smarthost or relay config (it comes with the config sync), or check that the standby's IP is in SPF.
- **Block lists.** If the MTA config uses DNS block lists, the standby needs a resolver that they answer. Spamhaus answers public resolvers (1.1.1.1, 8.8.8.8) with `127.255.255.254`, and Hestia's Exim takes that as "listed" and rejects all incoming mail. Test: `getent hosts 2.0.0.127.zen.spamhaus.org` must not print `127.255.255.x`. If a gateway delivers to the standby, whitelist its address.
- **Disk.** You need N days of full mail plus about 10 KB per older message.

## 1. Both machines

```sh
apt install git rsync python3 python3-pip   # Debian/Ubuntu; rsync provides /usr/bin/rrsync
git clone <repo> /opt/maildir-standby
pip install /opt/maildir-standby
# "externally-managed-environment" (Debian 12+, Ubuntu 23.04+)? There is nothing to clash with, no dependencies:
pip install --break-system-packages /opt/maildir-standby
mkdir -p /etc/maildir-standby && chmod 700 /etc/maildir-standby
cp /opt/maildir-standby/examples/standby.conf /etc/maildir-standby/standby.conf   # edit it
```

Use the same `standby.conf` on both. At least `[general]`, `[source]` and the adapter section must match.

## 2. Standby: base system

Install the same MTA and Dovecot major versions as the source (for Hestia: `exim4-daemon-heavy dovecot-imapd dovecot-pop3d`). Do not install the panel itself. Then:

```sh
cp packaging/dovecot-99-maildir-standby.conf /etc/dovecot/conf.d/99-maildir-standby.conf
ssh-keygen -t ed25519 -N '' -f /etc/maildir-standby/source_key -C maildir-standby
```

## 3. Source: view + gate

```sh
msb-view refresh            # creates read-only bind mounts under [source] view_dir
msb-view list
```

Add this to `/root/.ssh/authorized_keys`, with the standby's public key and the IP it connects from:

```
restrict,from="STANDBY_IP",command="/usr/local/bin/msb-gate" ssh-ed25519 AAAA... maildir-standby
```

Then, from the standby:

```sh
ssh -i /etc/maildir-standby/source_key -o UserKnownHostsFile=/etc/maildir-standby/source_known_hosts \
    -o StrictHostKeyChecking=accept-new root@SOURCE msb-ping          # -> pong
ssh ... root@SOURCE id                                                  # -> denied
```

The bind mounts don't survive a reboot. The gate refreshes them on every rsync call, so nothing else is needed. To have them right after boot, run `msb-view refresh` from a boot unit.

## 4. Standby: first sync

```sh
msb-sync-config             # copies config, prepares users (adapter), runs [sync] post_commands
msb-mirror --dry            # shows what would happen
msb-mirror                  # recent mail (the first run can take hours; set [standby] parallel)
msb-mirror --full           # creates stubs in batches of stub_batch: repeat until the log stops saying "more stubs pending"
cp packaging/cron/maildir-standby /etc/cron.d/maildir-standby
```

Then check the log (`[general] log_file`) and log in over IMAP on the standby's private address with a real account. Compare the folder list, message count and a few UIDs (`doveadm fetch -u USER uid mailbox INBOX`) with the source.

During normal operation, leave the MTA's inbound port closed to the world on the standby. That way the two servers never both accept mail for the same mailboxes.

## 5. Controller

Fill in `[ctl]`, `[failover] steps` and the `[step:*]` sections, then:

```sh
msb-ctl status
msb-ctl check               # for your monitoring: exit 1 + reasons
msb-ctl failover --dry
msb-ctl failback --dry --force
```

## 6. Drill before you need it

1. **Private test.** Write the `FAILOVER` flag by hand and point only your own machine at the standby (hosts file, or DNAT limited to your IP). Use a real mail client for an hour: read, send, move, flag. Then run `msb-pushback <since>`, remove the flag and run `msb-mirror`. Check that everything appears on the source with no duplicates in the client.
2. **Real drill** on a quiet night: `msb-ctl failover`, wait, `msb-ctl failback`.
