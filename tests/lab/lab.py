"""End-to-end lab: a source and a standby container with real Dovecot, Postfix, OpenSSH and rsync.

usage: python3 tests/lab/lab.py directadmin|ispconfig|hestia [base image]

Copies mail, compares IMAP UIDs, fails over, receives and stores mail on the standby, fails back, and
checks that nothing is lost, duplicated or renumbered. The panel itself is not installed: the lab builds
the panel's file layout or database tables and a matching Dovecot configuration.
"""
import json
import subprocess
import sys
import textwrap
import time

PANEL = sys.argv[1]
BASE = sys.argv[2] if len(sys.argv) > 2 else "ubuntu:24.04"
V24 = BASE.startswith("debian:13")
SRC, STB, NET = "msb-src", "msb-stb", "msb-lab"
PW = "Lab-pass-1"
ARABIC = "\u0645\u0644\u0641\u0627\u062a"
SEP, PREFIX = (".", "INBOX.") if PANEL == "directadmin" else ("/", "")
MAILDIR = {"directadmin": "/home/fred/imap/example.com/%s/Maildir",
           "ispconfig": "/var/vmail/example.com/%s/Maildir",
           "hestia": "/home/web1/mail/example.com/%s"}[PANEL]
UID = {"directadmin": 1001, "ispconfig": 5000, "hestia": 1001}[PANEL]
STANDALONE = PANEL != "hestia"


def sh(box, cmd, ok=True, stdin=None):
    try:
        p = subprocess.run(["docker", "exec", "-i", box, "bash", "-c", cmd], capture_output=True, text=True,
                           input=stdin or "", timeout=120)
    except subprocess.TimeoutExpired as e:
        raise SystemExit("TIMEOUT on %s: %s\n%s%s\n%s" % (box, cmd[:300], e.stdout, e.stderr,
                         subprocess.run(["docker", "exec", box, "ps", "axf"], capture_output=True, text=True).stdout))
    if ok and p.returncode != 0:
        logs = sh(box, "tail -n 25 /var/log/dovecot.log /var/log/maildir-standby.log", ok=False).stdout
        raise SystemExit("FAILED on %s: %s\n%s%s\n%s" % (box, cmd[:300], p.stdout[-3000:], p.stderr[-3000:], logs))
    return p


def put(box, path, text):
    sh(box, "mkdir -p $(dirname %s) && cat > %s" % (path, path), stdin=textwrap.dedent(text))


def check(ok, what, detail=""):
    print(("ok    " if ok else "FAIL  ") + what)
    sys.stdout.flush()
    if not ok:
        print(detail)
        for box in (SRC, STB):
            print("---", box)
            print(sh(box, "tail -n 40 /var/log/maildir-standby.log /var/log/dovecot.log /var/log/mail.log 2>/dev/null; "
                          "doveconf -n 2>&1 | head -80", ok=False).stdout)
        sys.exit(1)


CLIENT = r'''
import imaplib, json, smtplib, sys
what, args = sys.argv[1], json.loads(sys.argv[2])
def imap(user, pw):
    c = imaplib.IMAP4("127.0.0.1"); c.login(user, pw); return c
if what == "list":                        # {folder: {uid: subject}} for one account
    c, out = imap(args["user"], args["pw"]), {}
    for line in c.list()[1]:
        name = line.decode().rsplit(' "', 1)[-1].strip('"') if line.endswith(b'"') else line.decode().split()[-1]
        if c.select('"%s"' % name, readonly=True)[0] != "OK": continue
        box = out[name] = {}
        for item in c.uid("FETCH", "1:*", "(FLAGS BODY.PEEK[HEADER.FIELDS (SUBJECT)])")[1]:
            if isinstance(item, tuple):
                uid = item[0].split(b"UID ")[1].split()[0].decode()
                box[uid] = item[1].decode().strip().partition(": ")[2]
    print(json.dumps(out))
elif what == "body":
    c = imap(args["user"], args["pw"]); c.select("INBOX", readonly=True)
    print(c.uid("FETCH", args["uid"], "(BODY.PEEK[])")[1][0][1].decode())
elif what == "append":
    c = imap(args["user"], args["pw"])
    r = c.append('"%s"' % args["folder"], None, None, ("Subject: %s\r\n\r\nx\r\n" % args["subject"]).encode())
    assert r[0] == "OK", r
elif what == "seen":
    c = imap(args["user"], args["pw"]); c.select("INBOX"); c.uid("STORE", args["uid"], "+FLAGS", "(\\Seen)")
elif what == "smtp":
    s = smtplib.SMTP("127.0.0.1", args.get("port", 25))
    if "user" in args: s.login(args["user"], args["pw"])
    s.sendmail("sender@other.org", [args["to"]], "Subject: %s\r\n\r\nhello\r\n" % args["subject"]); s.quit()
elif what == "lmtp":
    s = smtplib.LMTP("/run/dovecot/lmtp")
    s.sendmail("sender@other.org", [args["to"]], "Subject: %s\r\n\r\nhello\r\n" % args["subject"]); s.quit()
'''


def client(box, what, ok=True, **args):
    args.setdefault("pw", PW)
    if what in ("smtp", "lmtp") and "user" not in args:
        args.pop("pw")
    return sh(box, "python3 /root/client.py %s \"$(cat)\"" % what, ok=ok, stdin=json.dumps(args))


def listing(box, user="info@example.com"):
    return json.loads(client(box, "list", user=user).stdout)


def dovecot_source():
    """Standalone panels: the source also stores mail compressed, as CyberPanel does."""
    if not STANDALONE:
        return dovecot_logins()
    if V24:
        return "mail_plugins {\n  mail_compress = yes\n}\nmail_compress_write_method = gz\n" + dovecot_logins()
    return "mail_plugins = zlib\nplugin {\n  zlib_save = gz\n}\n" + dovecot_logins()


def dovecot_logins():
    if V24:
        sh(SRC, "sed 's/^\\([a-z]*\\):/\\1@example.com:{CRYPT}/' /etc/virtual/example.com/passwd > /etc/dovecot/lab-users")
        pwfile = "passwd-file {\n  passwd_file_path = /etc/dovecot/lab-users\n}\n"
        return ("auth_allow_cleartext = yes\nmail_driver = maildir\nmail_path = ~/Maildir\npassdb " + pwfile
                + "userdb " + pwfile)
    if PANEL == "directadmin":
        a = "{\n  driver = passwd-file\n  args = username_format=%n /etc/virtual/%d/passwd\n}\n"
        return "mail_location = maildir:~/Maildir\npassdb " + a + "userdb " + a
    if PANEL == "hestia":
        a = "{\n  driver = passwd-file\n  args = username_format=%n /etc/exim4/domains/%d/passwd\n}\n"
        return "mail_location = maildir:%h/mail/%d/%n\npassdb " + a + "userdb " + a
    # the queries of ISPConfig's own template
    put(SRC, "/etc/dovecot/dovecot-sql.conf", """\
        driver = mysql
        connect = host=/run/mysqld/mysqld.sock dbname=dbispconfig user=ispconfig password=lab
        default_pass_scheme = CRYPT
        password_query = SELECT email as user, password FROM mail_user WHERE (login = '%u' OR email = '%u') AND `disable%Ls` = 'n' AND server_id = '1'
        user_query = SELECT email as user, maildir as home, CONCAT( maildir_format, ':', maildir, '/', IF(maildir_format='maildir','Maildir',maildir_format)) as mail, uid, gid FROM mail_user WHERE (login = '%u' OR email = '%u') AND server_id = '1'
        """)
    a = "{\n  driver = sql\n  args = /etc/dovecot/dovecot-sql.conf\n}\n"
    return "passdb " + a + "userdb " + a


def setup_accounts(pw_hash):
    """info (mail), new (never got mail), off (suspended); sales@ forwards to info."""
    if PANEL == "directadmin":
        sh(SRC, "groupadd -g 1001 fred; useradd -m -u 1001 -g 1001 fred")
        put(SRC, "/etc/virtual/domainowners", "example.com: fred\n")
        line = "%s:%s:1001:1001::/home/fred/imap/example.com/%s:/bin/false\n"
        put(SRC, "/etc/virtual/example.com/passwd", line % ("info", pw_hash, "info") + line % ("new", pw_hash, "new")
            + line % ("off", "!" + pw_hash, "off"))
        put(SRC, "/etc/virtual/example.com/aliases", "sales: info@example.com\n*: :fail:\n")
    elif PANEL == "hestia":
        sh(SRC, "groupadd -g 1001 web1; useradd -m -u 1001 -g 1001 web1; mkdir -p /etc/exim4/domains "
                "/usr/local/hestia/ssl /home/web1/conf/mail/example.com /home/web1/mail; chown web1:web1 /home/web1/mail; chmod 755 /home/web1; "
                "ln -s /home/web1/conf/mail/example.com /etc/exim4/domains/example.com")
        put(SRC, "/home/web1/conf/mail/example.com/passwd",
            "info:{CRYPT}%s:web1:web1::/home/web1::userdb_quota_rule=*:storage=0M\n" % pw_hash)
        sh(SRC, "sed -i 's/:web1:web1:/:1001:1001:/' /home/web1/conf/mail/example.com/passwd")
    else:
        sh(SRC, "groupadd -g 5000 vmail; useradd -u 5000 -g 5000 -d /var/vmail -m vmail; (mysqld_safe >/dev/null 2>&1 &); "
                "for i in $(seq 30); do mysqladmin ping >/dev/null 2>&1 && break; sleep 1; done")
        yn = lambda n: "`%s` enum('n','y') NOT NULL default 'n'" % n               # noqa: E731
        flags = ["disabledeliver", "disableimap", "disablepop3", "disablesmtp", "disablelmtp", "disabledoveadm", "disablelda"]
        user = ("INSERT INTO mail_user (server_id,email,login,password,maildir,postfix,disableimap) VALUES "
                "(1,'%s@example.com','%s@example.com','{}','/var/vmail/example.com/%s','y','%s');\n")
        put(SRC, "/root/db.sql", (
            "CREATE DATABASE dbispconfig; USE dbispconfig;\n"
            "CREATE USER ispconfig@localhost IDENTIFIED BY 'lab'; GRANT SELECT ON dbispconfig.* TO ispconfig@localhost;\n"
            "CREATE TABLE mail_user (server_id int, email varchar(255), login varchar(255), password varchar(255), "
            "uid int default 5000, gid int default 5000, maildir varchar(255), maildir_format varchar(255) default 'maildir', "
            "cc text, postfix enum('n','y') default 'y', " + ", ".join(map(yn, flags)) + ");\n"
            "CREATE TABLE mail_domain (server_id int, domain varchar(255), active enum('n','y'));\n"
            "CREATE TABLE mail_forwarding (server_id int, source varchar(255), destination text, "
            "type enum('alias','aliasdomain','forward','catchall'), active enum('n','y'));\n"
            "INSERT INTO mail_domain VALUES (1,'example.com','y');\n"
            "INSERT INTO mail_forwarding VALUES (1,'sales@example.com','info@example.com','alias','y');\n"
            + "".join(user % (n, n, n, off) for n, off in (("info", "n"), ("new", "n"), ("off", "y")))
        ).replace("{}", pw_hash))
        sh(SRC, "mysql < /root/db.sql")


def seed_mail():
    now = int(time.time())
    py = r'''
import gzip, os, sys, time
root, uid, now, pack = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4] == "gz"
for folder in ("", "/.Sent", "/.&BkUGRAZBBicGKg-", "/.Trash"):
    for sub in ("cur", "new", "tmp"): os.makedirs(root + folder + "/" + sub, exist_ok=True)
    if folder: open(root + folder + "/maildirfolder", "w").close()
def msg(folder, days, n):
    t = now - days * 86400
    data = ("From: a@other.org\r\nSubject: %s day%d n%d\r\nContent-Type: text/plain\r\n\r\n" % (folder or "inbox", days, n)
            + "FULL BODY line\r\n" * 50).encode()
    p = "%s%s/cur/%d.M%dP1.lab,S=%d:2,S" % (root, folder, t, n, len(data))
    if pack and n % 2: data = gzip.compress(data)       # like Dovecot's zlib plugin: S= is the plain size
    open(p, "wb").write(data); os.utime(p, (t, t))
for i in range(5): msg("", 60 + i, i); msg("", 1 + i, 10 + i)
msg("/.Sent", 50, 1); msg("/.Sent", 2, 2); msg("/.&BkUGRAZBBicGKg-", 3, 1); msg("/.Trash", 1, 1)
'''
    put(SRC, "/root/seed.py", py)
    root = MAILDIR % "info"
    top = {"directadmin": "/home/fred/imap", "ispconfig": "/var/vmail/example.com", "hestia": "/home/web1/mail"}[PANEL]
    sh(SRC, "python3 /root/seed.py %s %d %d %s && chown -R %d:%d %s"
       % (root, UID, now, "gz" if STANDALONE else "plain", UID, UID, top))


def conf(box):
    post = ["doveconf -n >/dev/null && systemctl reload-or-restart dovecot"]
    if STANDALONE:
        post.append("postfix check && systemctl reload-or-restart postfix")
    services = "dovecot postfix" if STANDALONE else "dovecot"
    put(box, "/etc/maildir-standby/standby.conf",
        "[source]\nhost = %s\nadapter = %s\n[sync]\npost_commands =\n    %s\n[ctl]\nstandby = local\n"
        "source_ready = %s:143\ndrain_seconds = 1\n[failover]\nsteps = services\n[step:services]\nservices = %s\n"
        % (SRC, PANEL, "\n    ".join(post), SRC, services))


def build():
    subprocess.run("docker rm -f %s %s; docker network rm %s" % (SRC, STB, NET), shell=True, capture_output=True)
    subprocess.run(["docker", "build", "-q", "-t", "msb-lab", "--build-arg", "BASE=" + BASE, "-f",
                    "tests/lab/Dockerfile", "."], check=True)
    subprocess.run(["docker", "network", "create", NET], check=True, capture_output=True)
    for box in (SRC, STB):
        subprocess.run(["docker", "run", "-d", "--privileged", "--name", box, "--hostname", box, "--network", NET, "msb-lab"],
                       check=True, capture_output=True)
        put(box, "/root/client.py", CLIENT)
        conf(box)

    # source: its own Dovecot configuration
    pw_hash = sh(SRC, "openssl passwd -6 '%s'" % PW).stdout.strip()
    sh(SRC, "rm -rf /etc/dovecot/conf.d/* && echo '!include conf.d/*.conf' > /etc/dovecot/dovecot.conf")
    setup_accounts(pw_hash)
    head = ""
    if V24:
        v = sh(SRC, "dovecot --version").stdout.split()[0].split("-")[0]
        sh(SRC, "printf 'dovecot_config_version = %s\\ndovecot_storage_version = %s\\n!include conf.d/*.conf\\n' "
                "> /etc/dovecot/dovecot.conf" % (v, v))
    else:
        head = "disable_plaintext_auth = no\n"
    put(SRC, "/etc/dovecot/conf.d/10-panel.conf", head + "ssl = no\nprotocols = imap lmtp\nfirst_valid_uid = 100\n"
        "log_path = /var/log/dovecot.log\n" + dovecot_source()
        + "namespace inbox {\n  inbox = yes\n  separator = %s\n  prefix = %s\n}\n" % (SEP, PREFIX))
    seed_mail()
    sh(SRC, "doveconf -n >/dev/null && dovecot")

    # standby: docs/install.md and docs/panels.md
    sh(STB, "cp /src/packaging/dovecot-99-maildir-standby.conf /etc/dovecot/conf.d/99-maildir-standby.conf && "
            "ssh-keygen -q -t ed25519 -N '' -f /etc/maildir-standby/source_key -C maildir-standby && "
            "ssh-keyscan -t ed25519 %s > /etc/maildir-standby/source_known_hosts 2>/dev/null" % SRC)
    if STANDALONE:
        sh(STB, "cp /src/packaging/standalone/dovecot-%s.conf /etc/dovecot/conf.d/98-maildir-standby-logins.conf && "
                "sed -i 's/^!include auth-system/#&/' /etc/dovecot/conf.d/10-auth.conf && "
                "printf 'namespace inbox {\\n  separator = %s\\n  prefix = %s\\n}\\nlog_path = /var/log/dovecot.log\\n' "
                "> /etc/dovecot/conf.d/97-lab.conf && cat /src/packaging/standalone/postfix-main.cf >> /etc/postfix/main.cf && "
                "postconf -e maillog_file=/var/log/mail.log inet_interfaces=all inet_protocols=ipv4 mydestination=localhost && "
                "postconf -M submission/inet='submission inet n - y - - smtpd' && "
                "postconf -P submission/inet/smtpd_sasl_auth_enable=yes submission/inet/smtpd_tls_auth_only=no && "
                "postfix start </dev/null >/dev/null 2>&1"
                % ("2.4" if V24 else "2.3", SEP, PREFIX))
    pub = sh(STB, "cat /etc/maildir-standby/source_key.pub").stdout.strip()
    ip = subprocess.run(["docker", "inspect", "-f", "{{(index .NetworkSettings.Networks \"%s\").IPAddress}}" % NET, STB],
                        capture_output=True, text=True, check=True).stdout.strip()
    put(SRC, "/root/.ssh/authorized_keys", 'restrict,from="%s",command="/usr/local/bin/msb-gate" %s\n' % (ip, pub))


def gate():
    s = "ssh -i /etc/maildir-standby/source_key -o UserKnownHostsFile=/etc/maildir-standby/source_known_hosts -o BatchMode=yes"
    check(sh(STB, s + " root@%s msb-ping" % SRC).stdout.strip() == "pong", "the gate answers")
    check(sh(STB, s + " root@%s id" % SRC, ok=False).returncode != 0, "the gate refuses other commands")
    r = sh(STB, "rsync -e '%s' root@%s:/etc/shadow /tmp/stolen; test -e /tmp/stolen" % (s, SRC), ok=False)
    check(r.returncode != 0, "the gate does not serve /etc/shadow")
    r = sh(STB, "echo x > /tmp/x; rsync -e '%s' /tmp/x root@%s:%s/cur/x" % (s, SRC, MAILDIR % "info"), ok=False)
    check(r.returncode != 0 and sh(SRC, "test -e %s/cur/x" % (MAILDIR % "info"), ok=False).returncode != 0,
          "the gate does not accept uploads")


def no_trash(boxes):
    return {k: v for k, v in boxes.items() if "Trash" not in k}


def main():
    build()
    gate()
    before = listing(SRC)
    check(sum(map(len, before.values())) == 14, "source has its 14 messages", before)

    r = sh(STB, "msb-sync-config && msb-mirror && msb-mirror --full", ok=False)
    check(r.returncode == 0, "first sync", r.stdout + r.stderr)
    sh(STB, "systemctl start dovecot && systemctl is-active dovecot")
    got = listing(STB)
    check(no_trash(got) == no_trash(before), "standby shows the same folders, subjects and UIDs", (before, got))
    inbox = before["INBOX"]
    old = next(u for u, s in inbox.items() if "day60" in s)
    new = next(u for u, s in inbox.items() if "day1 " in s)
    b_old, b_new = (client(STB, "body", user="info@example.com", uid=u).stdout for u in (old, new))
    check("FULL BODY" in b_new, "recent mail is complete")
    check("FULL BODY" not in b_old and "older than 30 days" in b_old, "old mail is a readable stub", b_old)
    bodies = [client(STB, "body", user="info@example.com", uid=u).stdout for u in inbox]
    check(sum("FULL BODY" in b for b in bodies) == 5 and all("From: a@other.org" in b for b in bodies),
          "every message is readable, compressed ones too", bodies)
    check(client(STB, "list", ok=False, user="info@example.com", pw="wrong").returncode != 0, "a wrong password is refused")
    if STANDALONE:
        check(client(STB, "list", ok=False, user="off@example.com").returncode != 0, "a disabled account cannot log in")

    client(SRC, "append", user="info@example.com", folder="INBOX", subject="unread")
    uid = next(u for u, s in listing(SRC)["INBOX"].items() if s == "unread")
    sh(STB, "msb-mirror")
    client(SRC, "seen", user="info@example.com", uid=uid)
    sh(STB, "msb-mirror")
    before = listing(SRC)
    check(no_trash(listing(STB)) == no_trash(before), "new mail and flag changes follow, UIDs stay")
    r = sh(STB, "msb-ctl check", ok=False)
    check(r.returncode == 0, "msb-ctl check is clean", r.stdout + r.stderr)

    # mail that reaches the source after the last mirror run: the standby never hears of its UIDs
    for f in ["INBOX"] + [f for f in before if f != "INBOX" and "Trash" not in f]:
        client(SRC, "append", user="info@example.com", folder=f, subject="after the last mirror")
    before = listing(SRC)
    r = sh(STB, "msb-ctl failover", ok=False)
    check(r.returncode == 0 and "FAIL " not in r.stdout, "failover", r.stdout + r.stderr)
    check(sh(STB, "msb-ctl check", ok=False).returncode == 1, "msb-ctl check reports the failover")
    sh(STB, "msb-mirror; msb-sync-config")
    if STANDALONE:
        client(STB, "smtp", to="info@example.com", subject="during failover")
        client(STB, "smtp", to="sales@example.com", subject="to the alias")
        client(STB, "smtp", to="new@example.com", subject="first mail ever")
        client(STB, "smtp", port=587, user="info@example.com", to="info@example.com", subject="authenticated")
        check(client(STB, "smtp", ok=False, to="nobody@example.com", subject="x").returncode != 0, "unknown address refused")
        check(client(STB, "smtp", ok=False, to="x@elsewhere.org", subject="x").returncode != 0, "not an open relay")
        want = {"during failover", "to the alias", "authenticated"}
    else:
        client(STB, "lmtp", to="info@example.com", subject="during failover")
        want = {"during failover"}
    folders = [f for f in before if f != "INBOX" and "Trash" not in f]
    for f in folders:
        client(STB, "append", user="info@example.com", folder=f, subject="stored on standby")
    for _ in range(20):
        during = listing(STB)
        if want <= set(during["INBOX"].values()):
            break
        time.sleep(1)
    check(want <= set(during["INBOX"].values()), "mail arrives on the standby", during)

    r = sh(STB, "msb-ctl failback", ok=False)
    check(r.returncode == 0 and "FAIL " not in r.stdout, "failback", r.stdout + r.stderr)
    # new mail right after the failback must not reuse a UID the standby handed out
    for f in ["INBOX"] + folders:
        client(SRC, "append", user="info@example.com", folder=f, subject="after failback")
    after = listing(SRC)
    check(want <= set(after["INBOX"].values()), "the failover's mail is on the source", after)
    for f in ["INBOX"] + folders:
        check(all(after[f].get(u) == s for u, s in before[f].items()), "%s: existing UIDs unchanged" % ascii(f))
        clash = {u: (s, after[f][u]) for u, s in during[f].items() if u in after[f] and after[f][u] != s}
        check(not clash, "%s: no UID means two messages" % ascii(f), (clash, during[f], after[f]))
        subjects = [s for s in after[f].values()]
        check(len(subjects) == len(set(subjects)), "%s: no duplicates" % ascii(f), subjects)
        check(f == "INBOX" or "stored on standby" in subjects, "%s: stored mail came back" % ascii(f), subjects)
    if STANDALONE:
        got = listing(SRC, "new@example.com")
        check("first mail ever" in got["INBOX"].values(), "a mailbox born during the failover came back", got)
    r = sh(STB, "msb-pushback $(( $(date +%s) - 3600 ))")
    check("imported 0," in r.stdout, "a second pushback adds nothing", r.stdout)
    sh(STB, "msb-mirror && msb-mirror --full")
    check(no_trash(listing(STB)) == no_trash(listing(SRC)), "both servers are identical again")
    check(sh(STB, "msb-ctl check", ok=False).returncode == 0, "msb-ctl check is clean again")
    print("LAB PASSED: %s on %s" % (PANEL, BASE))


main()
