"""Unit tests that run anywhere (no root, no ssh): python -m unittest discover -s tests"""
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "src")
sys.path.insert(0, SRC)


# NTFS does not allow ':' in file names; real maildir names ('...:2,S') are only used on POSIX
FL = ":2,S" if os.name != "nt" else ""
FL2 = ":2,RS" if os.name != "nt" else ""


def posix(p):
    """Absolute path usable on POSIX and Windows ('C:\\x\\y' -> '/x/y' on the current drive)."""
    p = os.path.abspath(p).replace(os.sep, "/")
    return p[2:] if len(p) > 1 and p[1] == ":" else p


class Tree:
    """A fake Hestia server: <root>/home/<user>/mail/<domain>/<local>/..."""

    def __init__(self):
        self.root = posix(tempfile.mkdtemp(prefix="msb-"))
        self.now = time.time()

    def account(self, user="web1", domain="example.com", local="info"):
        p = "%s/home/%s/mail/%s/%s" % (self.root, user, domain, local)
        for sub in ("cur", "new", "tmp"):
            os.makedirs(p + "/" + sub, exist_ok=True)
        return p

    def msg(self, box, days_old, sub="cur", flags=FL, body=b"hello\n"):
        t = int(self.now - days_old * 86400)
        name = "%d.M%dP1.host%s" % (t, int(days_old * 1000), flags if sub == "cur" else "")
        path = "%s/%s/%s" % (box, sub, name)
        with open(path, "wb") as f:
            f.write(b"From: a@b.c\r\nSubject: s\r\nContent-Type: multipart/mixed; boundary=x\r\n"
                    b" continued\r\n\r\n" + body)
        os.utime(path, (t, t))
        return path

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)


def make_cfg(tree, extra=""):
    path = tree.root + "/standby.conf"
    with open(path, "w") as f:
        f.write("[general]\ndays = 30\nstate_dir = %s/state\nlog_file = %s/log\n"
                "[source]\nadapter = hestia\n%s" % (tree.root, tree.root, extra))
    os.makedirs(tree.root + "/state", exist_ok=True)
    os.environ["MSB_CONFIG"] = path
    from maildir_standby.config import Config
    return Config(path)


def hestia_with_root(root):
    import maildir_standby.adapters.hestia as h
    h.ROOT = root
    return h


class PathGuardTest(unittest.TestCase):
    def test_accept_and_reject(self):
        from maildir_standby.adapters import Account
        from maildir_standby.source.paths import PathGuard
        g = PathGuard([Account("info@ex.com", "/home/u/mail/ex.com/info")], (".Trash", ".Junk"))
        self.assertEqual(g.message("/home/u/mail/ex.com/info/cur/1.M1:2,S")[2:], ("cur", "1.M1:2,S"))
        self.assertEqual(g.message("/home/u/mail/ex.com/info/.Sent/new/1.M1")[1], ".Sent")
        for bad in ("/home/u/mail/ex.com/info/.Trash/cur/1", "/home/u/mail/ex.com/info/.Trash.Old/cur/1",
                    "/home/u/mail/ex.com/other/cur/1", "/home/u/mail/ex.com/info/../x/cur/1",
                    "/home/u/mail/ex.com/info/tmp/1", "/etc/passwd", "/home/u/mail/ex.com/info/cur/a/b"):
            self.assertIsNone(g.message(bad), bad)
        self.assertEqual(g.uidnext_mark("/home/u/mail/ex.com/info/dovecot-standby-uidnext")[1], None)


class ManifestTest(unittest.TestCase):
    def setUp(self):
        self.t = Tree()
        self.box = self.t.account()
        self.new = self.t.msg(self.box, 1)
        self.old = self.t.msg(self.box, 90)
        os.makedirs(self.box + "/.Trash/cur")
        self.t.msg(self.box + "/.Trash", 1)
        open(self.box + "/dovecot-uidlist", "w").write("3 V1 N5 G0\n")
        make_cfg(self.t)
        hestia_with_root(self.t.root)

    def tearDown(self):
        self.t.cleanup()

    def run_manifest(self, *args):
        from maildir_standby.source import manifest
        buf = io.StringIO()
        old, sys.stdout = sys.stdout, buf
        try:
            manifest.main(list(args))
        finally:
            sys.stdout = old
        return [l.split("\t") for l in buf.getvalue().splitlines()]

    def test_recent(self):
        rows = self.run_manifest()
        kinds = {r[0]: r for r in rows}
        self.assertEqual(kinds["A"][2], "info@example.com")
        self.assertIn(["R", self.new], rows)
        self.assertNotIn(["O", self.old], rows)
        self.assertIn(["S", self.box + "/dovecot-uidlist"], rows)
        self.assertFalse(any(".Trash" in r[1] for r in rows))

    def test_all(self):
        rows = self.run_manifest("--all")
        self.assertIn(["O", self.old], rows)
        self.assertIn(["R", self.new], rows)


class ImportTest(unittest.TestCase):
    def setUp(self):
        self.t = Tree()
        self.box = self.t.account()
        self.cfg = make_cfg(self.t)
        hestia_with_root(self.t.root)

    def tearDown(self):
        self.t.cleanup()

    def tar(self, members):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tf:
            for name, data in members:
                ti = tarfile.TarInfo(name.lstrip("/"))
                ti.size, ti.mtime = len(data), int(time.time())
                tf.addfile(ti, io.BytesIO(data))
        buf.seek(0)
        return buf

    def test_import(self):
        from maildir_standby.adapters.hestia import HestiaAdapter
        from maildir_standby.source.importer import Importer
        existing = self.t.msg(self.box, 1)
        ex_name = os.path.basename(existing).split(":2,")[0] + FL2
        stream = self.tar([
            (self.box + "/new/111.M1.standby", b"Subject: new\r\n\r\nx"),
            (self.box + "/.Sent/cur/112.M1.standby" + FL, b"Subject: sent\r\n\r\nx"),
            (self.box + "/cur/" + ex_name, b"dup"),                         # same message, other flags
            (self.box + "/.Trash/cur/113.M1.standby", b"trash"),
            ("/etc/cron.d/evil", b"x"),
            (self.box + "/dovecot-standby-uidnext", b"4242"),
        ])
        imp = Importer(self.cfg, HestiaAdapter(self.cfg).accounts(), dry_doveadm=True)
        out = io.StringIO()
        old, sys.stdout = sys.stdout, out
        try:
            rc = imp.run(stream)
        finally:
            sys.stdout = old
        self.assertEqual(rc, 0)
        self.assertEqual(imp.seen, {"imported": 2, "exists": 1, "bad path": 2, "uidnext": 1})
        self.assertTrue(os.path.exists(self.box + "/new/111.M1.standby"))
        self.assertTrue(os.path.exists(self.box + "/.Sent/maildirfolder"))
        self.assertFalse(os.path.exists(self.box + "/.Trash"))
        # re-running adds nothing
        imp2 = Importer(self.cfg, HestiaAdapter(self.cfg).accounts(), dry_doveadm=True)
        stream.seek(0)
        sys.stdout = io.StringIO()
        try:
            imp2.run(stream)
        finally:
            sys.stdout = old
        self.assertEqual(imp2.seen["imported"], 0)


class MirrorPlanTest(unittest.TestCase):
    def setUp(self):
        self.t = Tree()
        self.cfg = make_cfg(self.t)

    def tearDown(self):
        self.t.cleanup()

    def test_plan(self):
        from maildir_standby.standby.mirror import Mirror
        m = Mirror(self.cfg, full=True)
        b = "/home/u/mail/ex.com/info"
        now = time.time()
        R = {b + "/cur/100.A:2,S", b + "/cur/101.B:2,S", b + "/cur/104.E:2,"}
        O = {b + "/cur/102.C:2,S", b + "/cur/103.D:2,S"}
        loc = {
            b + "/cur/100.A:2,S": (False, now),        # in place
            b + "/new/101.B": (False, now),            # moved new -> cur on the source: rename
            b + "/cur/102.C:2,S": (False, now - 99 * 86400),   # aged out: convert to stub
            b + "/cur/104.E:2,": (True, now),          # stub but recent now: unstub + fetch
            b + "/cur/999.Z:2,S": (True, now),         # gone on source: delete (full mode)
        }
        rename, unstub, fetch, convert, need, delete = m.plan(R, O, loc)
        self.assertEqual(rename, [(b + "/new/101.B", b + "/cur/101.B:2,S")])
        self.assertEqual(unstub, [b + "/cur/104.E:2,"])
        self.assertEqual(fetch, [b + "/cur/104.E:2,"])
        self.assertEqual(convert, [b + "/cur/102.C:2,S"])
        self.assertEqual(need, [b + "/cur/103.D:2,S"])
        self.assertEqual(delete, [b + "/cur/999.Z:2,S"])

    def test_compressed_header(self):
        import bz2
        import gzip
        from maildir_standby.maildir import NO_HEADER, message_header
        p, plain = os.path.join(self.t.root, "m"), b"Subject: s\r\nTo: a\r\n\r\nBODY\r\n" * 9
        for data, want in ((plain, plain[:21]), (gzip.compress(plain), plain[:21]), (bz2.compress(plain), plain[:21]),
                           (gzip.compress(plain)[:15], NO_HEADER), (b"\x28\xb5\x2f\xfdxx", NO_HEADER)):
            with open(p, "wb") as f:
                f.write(data)
            self.assertEqual(message_header(p), want)

    def test_stub(self):
        from maildir_standby.standby.mirror import Mirror
        m = Mirror(self.cfg)
        box = self.t.account()
        m.accounts[box] = ("info@example.com", 0, 0)
        p = self.t.msg(box, 90, body=b"BIG ATTACHMENT")
        self.assertTrue(m.convert_to_stub(p))
        data = open(p, "rb").read()
        self.assertIn(b"Subject: s", data)
        self.assertNotIn(b"multipart", data)
        self.assertNotIn(b"continued", data)       # folded part of the dropped header
        self.assertNotIn(b"BIG ATTACHMENT", data)
        self.assertIn(b"older than 30 days", data)


class PushbackTest(unittest.TestCase):
    def test_uidnext(self):
        from maildir_standby.standby.pushback import uidnext_of
        d = posix(tempfile.mkdtemp())
        open(d + "/dovecot-uidlist", "w").write("3 V1537285658 N84530 G9f\n1 :x\n")
        self.assertEqual(uidnext_of(d, 0), 84530)
        self.assertIsNone(uidnext_of(d, time.time() + 100))
        with open(d + "/dovecot-uidlist", "a") as f:        # Dovecot appended new mail, header unchanged
            f.write("84530 :a\n84531 W99 :b\n")
        self.assertEqual(uidnext_of(d, 0), 84532)
        shutil.rmtree(d)


class RaiseUidsTest(unittest.TestCase):
    def test_gap(self):
        from maildir_standby.standby.pushback import uidnext_of
        from maildir_standby.standby.raiseuids import raise_box
        d = tempfile.mkdtemp()
        p = os.path.join(d, "dovecot-uidlist")
        self.assertFalse(raise_box(d, 1000))                                # no uidlist
        with open(p, "wb") as f:
            f.write(b"3 V1 N10 Gabc\n9 :a\n12 :b\n")                       # the header is behind the lines
        open(os.path.join(d, "dovecot.index.log"), "w").close()
        start = time.time() - 0.5
        self.assertTrue(raise_box(d, 1000))
        with open(p, "rb") as f:
            self.assertEqual(f.read(), b"3 V1 N1013 Gabc\n9 :a\n12 :b\n")
        self.assertEqual(sorted(os.listdir(d)), ["dovecot-uidlist"])
        self.assertIsNone(uidnext_of(d, start))                             # not reported as used
        shutil.rmtree(d)


class CompileTest(unittest.TestCase):
    def test_all_modules_import(self):
        r = subprocess.run([sys.executable, "-m", "compileall", "-q", SRC], capture_output=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
