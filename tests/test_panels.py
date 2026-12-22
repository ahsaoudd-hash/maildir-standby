"""Panel adapters against fake servers: python -m unittest discover -s tests"""
import contextlib
import io
import json
import os
import subprocess
import unittest
from unittest import mock

from test_core import Tree, make_cfg

from maildir_standby.adapters import ADAPTERS, Adapter, cpanel, cyberpanel, directadmin, ispconfig, iredmail, load, sql
from maildir_standby.adapters.logins import LOCKED, address, scheme, targets
from maildir_standby.source import importer, manifest
from maildir_standby.standby import logins as out

OWNER = mock.patch.object(Adapter, "owner", staticmethod(lambda path: (5000, 5000)))


class Base(unittest.TestCase):
    def setUp(self):
        self.t = Tree()
        OWNER.start()
        self.addCleanup(OWNER.stop)
        self.addCleanup(self.t.cleanup)
        err = contextlib.redirect_stderr(io.StringIO())
        self.err = err.__enter__()
        self.addCleanup(err.__exit__, None, None, None)

    def cfg(self, name, extra=""):
        cfg = make_cfg(self.t, "\n[adapter:%s]\n%s\n" % (name, extra))
        cfg.cp.set("source", "adapter", name)
        return cfg

    def file(self, path, text):
        p = self.t.root + path
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)

    def db(self, module, tables):
        """Fake the SQL client: the first key contained in the query gives the rows."""
        def q(opts, database, text):
            for key, rows in tables.items():
                if key in text:
                    return [list(r) for r in rows]
            raise AssertionError("unexpected query: " + text)
        p = mock.patch.object(module, "query", q)
        p.start()
        self.addCleanup(p.stop)

    def root(self, module):
        for m in {module, directadmin}:
            p = mock.patch.object(m, "ROOT", self.t.root)
            p.start()
            self.addCleanup(p.stop)

    def data(self, ad):
        d = json.loads(json.dumps(ad.logins().as_dict()))
        out.render(d)                                   # everything exported must pass the standby's checks
        return d, {u["email"]: u for u in d["logins"]}


class SqlPanels(Base):
    def test_iredmail(self):
        def box(user, active="1", fmt="maildir", imap="1"):
            return [user, "{SSHA512}abc=", "/var/vmail", "vmail1", "Example.com/i/n/f/%s-2026/" % user.split("@")[0],
                    fmt, "Maildir", active, imap, "example.com"]
        self.db(iredmail, {
            "FROM mailbox": [box("info@example.com"), box("off@example.com", active="0"),
                             box("big@example.com", fmt="mdbox"), box("noimap@example.com", imap="0")],
            "FROM domain": [["example.com"]],
            "FROM forwardings": [["info@example.com", "info@example.com"], ["info@example.com", "x@other.org"],
                                 ["list@example.com", "info@example.com"], ["example.com", "info@example.com"]],
            "FROM alias_domain": [["example.net", "example.com"]],
        })
        ad = load(self.cfg("iredmail"))
        self.assertIn(("info@example.com", "/var/vmail/vmail1/example.com/i/n/f/info-2026/Maildir"),
                      [tuple(a) for a in ad.accounts()])
        self.assertEqual(ad.view_paths(), ["/var/vmail/vmail1"])
        d, u = self.data(ad)
        self.assertEqual(sorted(u), ["info@example.com", "noimap@example.com"])
        self.assertEqual(u["noimap@example.com"]["hash"], LOCKED)
        self.assertEqual(d["domains"], ["example.com", "example.net"])
        al = d["aliases"]
        self.assertEqual(al["info@example.com"], ["info@example.com", "x@other.org"])
        self.assertEqual(al["@example.com"], ["info@example.com"])
        self.assertEqual(al["noimap@example.com"], ["noimap@example.com"])      # not eaten by the catch-all
        self.assertEqual(al["list@example.net"], ["list@example.com"])

    def ispconfig_tables(self, ids=(["1"],)):
        def u(email, login="", pw="$6$x$y", cc="", postfix="y", nodeliver="n", noimap="n", fmt="maildir"):
            d, n = email.split("@")[1], email.split("@")[0]
            return [email, login or email, pw, "/var/vmail/%s/%s" % (d, n), fmt, "5000", "5000", cc, postfix,
                    nodeliver, noimap, "n"]
        return {
            "DISTINCT server_id": ids,
            "FROM mail_user": [u("a@example.com", login="web1a", cc="copy@other.org"),
                               u("b@example.com", noimap="y"), u("c@off.com")],
            "FROM mail_domain": [["example.com"]],
            "FROM mail_forwarding": [["sales@example.com", "a@example.com, b@example.com", "alias"],
                                     ["@example.net", "@example.com", "aliasdomain"],
                                     ["@example.com", "a@example.com", "catchall"]],
        }

    def test_ispconfig(self):
        self.db(ispconfig, self.ispconfig_tables())
        ad = load(self.cfg("ispconfig"))
        self.assertEqual(ad.accounts()[0].path, "/var/vmail/example.com/a/Maildir")
        self.assertEqual(ad.view_paths(), ["/var/vmail/example.com", "/var/vmail/off.com"])
        d, u = self.data(ad)
        self.assertEqual(sorted(u), ["a@example.com", "b@example.com"])          # c: domain is off
        self.assertEqual(u["a@example.com"]["names"], ["web1a"])
        self.assertEqual(u["b@example.com"]["hash"], LOCKED)
        self.assertEqual(d["aliases"]["a@example.com"], ["a@example.com", "copy@other.org"])
        self.assertEqual(d["aliases"]["b@example.com"], ["b@example.com"])
        self.assertEqual(d["aliases"]["sales@example.net"], ["sales@example.com"])
        self.assertEqual(d["aliases"]["@example.net"], ["a@example.com"])

    def test_ispconfig_needs_server_id(self):
        self.db(ispconfig, self.ispconfig_tables(ids=(["1"], ["2"])))
        with self.assertRaises(SystemExit):
            load(self.cfg("ispconfig")).accounts()
        self.assertTrue(load(self.cfg("ispconfig", "server_id = 1")).accounts())

    def test_cyberpanel(self):
        self.db(cyberpanel, {
            "FROM e_users": [["a@example.com", "$2b$12$abc", "maildir:/home/vmail/example.com/a/Maildir"],
                             ["b@example.com", "{CRYPT}$6$x", "mbox:/x"]],
            "FROM e_domains": [["example.com"]],
            "FROM e_forwardings": [["fwd@example.com", "a@example.com"]],
            "SHOW TABLES": [["e_catchall"]],
            "FROM e_catchall": [["example.com", "a@example.com"]],
        })
        ad = load(self.cfg("cyberpanel"))
        self.assertEqual(ad.view_paths(), ["/home/vmail/example.com"])
        d, u = self.data(ad)
        self.assertEqual(list(u), ["a@example.com"])
        self.assertEqual(u["a@example.com"]["hash"], "{CRYPT}$2b$12$abc")
        self.assertEqual(set(d["aliases"]), {"fwd@example.com", "@example.com", "a@example.com"})

    def test_sql_client(self):
        def run(argv, **kw):
            self.argv = argv
            return subprocess.CompletedProcess(argv, self.rc, "a\\tb\tNULL\nc\t\n", "no access")
        with mock.patch.object(sql.subprocess, "run", run):
            self.rc = 0
            self.assertEqual(sql.query({"defaults_file": "/x.cnf"}, "vmail", "Q"), [["a\tb", ""], ["c", ""]])
            self.assertEqual(self.argv[1], "--defaults-extra-file=/x.cnf")
            sql.query({"engine": "pgsql"}, "vmail", "Q")
            self.assertEqual(self.argv[-1], "COPY (Q) TO STDOUT")
            self.rc = 1
            with self.assertRaises(SystemExit):
                sql.query({}, "vmail", "Q")


class FilePanels(Base):
    def test_directadmin(self):
        self.root(directadmin)
        self.file("/etc/virtual/domainowners", "example.com: fred\n")
        self.file("/etc/virtual/example.com/passwd",
                  "info:$6$a$b:1001:12::/home/fred/imap/example.com/info:/bin/false\n"
                  "big:!$6$a$b:1001:12::/data/imap/example.com/big:/bin/false\n../x:y\n")
        self.file("/etc/virtual/example.com/aliases",
                  "fred: fred\ninfo: boss@other.org\nrun: \"|/bin/x\"\n*: :fail:\n")
        ad = load(self.cfg("directadmin"))
        r = self.t.root
        self.assertEqual([a.path for a in ad.accounts()],
                         [r + "/home/fred/imap/example.com/info/Maildir", r + "/data/imap/example.com/big/Maildir"])
        self.assertEqual(ad.view_paths(), [r + "/data/imap", r + "/home/fred/imap"])
        d, u = self.data(ad)
        self.assertEqual(u["big@example.com"]["hash"], LOCKED)
        self.assertEqual(d["aliases"], {"info@example.com": ["info@example.com", "boss@other.org"]})

    def test_cpanel(self):
        self.root(cpanel)
        self.file("/etc/passwd", "fred:x:1001:1001::/home/fred:/bin/bash\n")
        self.file("/etc/userdomains", "example.com: fred\nold.com: fred\n*: nobody\n")
        self.file("/home/fred/etc/example.com/shadow", "info:$6$a$b:19000::::::\nbig:$6$a$b:19000::::::\n")
        self.file("/home/fred/mail/example.com/big/mailbox_format.cpanel", "mdbox")
        self.file("/etc/valiases/example.com", "sales@example.com: info@example.com,x@other.org\n"
                                               "*: \":fail: No Such User Here\"\n")
        self.file("/etc/vdomainaliases/old.com", "old.com: example.com\n")
        ad = load(self.cfg("cpanel"))
        self.assertEqual([a.email for a in ad.accounts()], ["info@example.com"])
        self.assertIn("mdbox", self.err.getvalue())
        self.assertEqual(ad.view_paths(), [self.t.root + "/home/fred/mail"])
        d, u = self.data(ad)
        self.assertEqual(list(u), ["info@example.com"])
        self.assertEqual(d["aliases"]["info@old.com"], ["info@example.com"])
        self.assertNotIn("@example.com", d["aliases"])

    def test_missing_domain_list_stops(self):
        for name, module in (("directadmin", directadmin), ("cpanel", cpanel)):
            self.root(module)
            with self.assertRaises(SystemExit):
                load(self.cfg(name)).accounts()

    def test_new_mailbox_survives_failback(self):
        self.root(directadmin)
        self.file("/etc/virtual/domainowners", "example.com: fred\n")
        self.file("/etc/virtual/example.com/passwd", "new:$6$a$b\n")
        cfg = self.cfg("directadmin")
        path = self.t.root + "/home/fred/imap/example.com/new/Maildir"
        with mock.patch.object(manifest, "Config", lambda: cfg), contextlib.redirect_stdout(io.StringIO()) as o:
            manifest.main([])
        self.assertEqual(o.getvalue(), "A\t%s\tnew@example.com\t5000\t5000\n" % path)
        ad = load(cfg)
        importer._create_account(path, ad.owner(path))
        self.assertTrue(os.path.isdir(path))
        with self.assertRaises(OSError):
            importer._create_account(path + "2", (0, 0))


class LoginFiles(Base):
    DATA = {"version": 1, "domains": ["example.com"],
            "logins": [{"email": "a@example.com", "hash": "{CRYPT}$6$x", "path": "/v/example.com/a/Maildir",
                        "uid": 5000, "gid": 5000, "names": ["web1a"]}],
            "aliases": {"@example.com": ["a@example.com"]}}

    def bad(self, **kw):
        d = json.loads(json.dumps(self.DATA))
        d["logins"][0].update({k: v for k, v in kw.items() if k in d["logins"][0]})
        d.update({k: v for k, v in kw.items() if k in d})
        with self.assertRaises(ValueError):
            out.render(d)

    def test_render(self):
        f = out.render(self.DATA)
        self.assertEqual(f["users"], "a@example.com:{CRYPT}$6$x:5000:5000::/v/example.com/a::"
                                     "userdb_mail=maildir:/v/example.com/a/Maildir\n"
                                     "web1a:{CRYPT}$6$x::::::user=a@example.com\n")
        self.assertIn("userdb_mail_path=/v/example.com/a/Maildir", out.render(self.DATA, v24=True)["users"])
        self.assertEqual(f["virtual_aliases"], "@example.com a@example.com\n")

    def test_injection_refused(self):
        self.bad(email="a@example.com:x")
        self.bad(hash="{PLAIN}x\nroot:")
        self.bad(path="/v/../etc")
        self.bad(uid=0)
        self.bad(names=["x y"])
        self.bad(domains=["a b"])
        self.bad(aliases={"x@example.com": ["|/bin/sh"]})
        self.bad(aliases={"x@example.com": []})

    def test_write_and_shrink(self):
        cfg = self.cfg("cpanel")
        files = out.render(self.DATA)
        with mock.patch.object(out.os, "geteuid", lambda: 1000, create=True):
            self.assertEqual(sorted(out.write(cfg, files)), sorted(out.FILES))
            self.assertEqual(out.write(cfg, files), [])
            with self.assertRaises(RuntimeError):
                out.write(cfg, dict(files, virtual_mailboxes=""))

    def test_values(self):
        self.assertEqual(targets('"|/usr/bin/x", :fail: no, A@B.com a@b.com /dev/null'), ["a@b.com"])
        self.assertIsNone(address("#x@b.com"))
        self.assertEqual(scheme("!!$6$x"), LOCKED)
        self.assertEqual(scheme(""), LOCKED)


class FolderNames(unittest.TestCase):
    def test_names(self):
        n = importer.mailbox_name
        self.assertEqual(n(".Sent.2026", ["INBOX", "INBOX.Sent", "INBOX.Sent.2026"]), "INBOX.Sent.2026")
        self.assertEqual(n(".Sent.2026", ["INBOX", "Sent/2026"]), "Sent/2026")
        self.assertEqual(n(".Sent.2026", []), "Sent/2026")
        self.assertEqual(n(".&BkUGRAZBBicGKg-", ["\u0645\u0644\u0641\u0627\u062a"]), "\u0645\u0644\u0641\u0627\u062a")
        self.assertEqual(n(".R&-D", []), "R&D")

    def test_every_adapter_loads(self):
        t = Tree()
        try:
            for name in ADAPTERS:
                cfg = make_cfg(t)
                cfg.cp.set("source", "adapter", name)
                self.assertEqual(load(cfg).name, name)
        finally:
            t.cleanup()


if __name__ == "__main__":
    unittest.main()
