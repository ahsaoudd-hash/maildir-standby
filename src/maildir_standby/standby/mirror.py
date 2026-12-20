"""msb-mirror (STANDBY): one-way mirror of the source's mail. The source is never modified.

  - mail from the last N days: full copies
  - older mail: STUBS = the original headers + a short note, under the SAME file name (mode 0400).
    With the source's dovecot-uidlist copied too, every message keeps its UID, so IMAP clients keep
    their local copies during a failover instead of deleting or re-downloading whole mailboxes.
    (Dovecot on the standby needs `maildir_broken_filename_sizes = yes`: stubs are smaller than the
    S= size in their names.)

usage: msb-mirror [--full] [--dry] [user@domain]
  default   (every 5 min) recent mail + small files; aged-out full copies become stubs
  --full    (hourly) also creates, renames and deletes stubs for all older mail
"""
import os
import subprocess
import sys
import tarfile
import tempfile
import threading
import time

from ..config import Config
from ..maildir import STUB_MODE, is_msg_path, is_skipped, log as _log, msg_key

DROP = (b"content-type:", b"content-transfer-encoding:", b"content-disposition:")


class Mirror:
    def __init__(self, cfg, full=False, dry=False, only=None):
        self.cfg, self.full, self.dry, self.only = cfg, full, dry, only
        self.st = cfg.state_dir
        self.since = time.time() - cfg.days * 86400
        self.skip = cfg.skip_folders
        self.par = cfg.getint("standby", "parallel")
        self.stub_batch = cfg.getint("standby", "stub_batch")
        g = cfg.get("standby", "mail_group")
        self.gid = __import__("grp").getgrnam(g).gr_gid if g else None
        self.note = cfg.stub_note()
        self.accounts = {}                      # account dir -> (email, uid, gid)

    def log(self, msg):
        _log(self.cfg, msg)

    # ---------------------------------------------------------------- remote side
    def get_manifest(self):
        cmd = "msb-manifest" + (" --all" if self.full else "") + (" " + self.only if self.only else "")
        r = subprocess.run(self.cfg.ssh_base()[:1] + ["-C"] + self.cfg.ssh_base()[1:] + [cmd],
                           capture_output=True, text=True, timeout=900, stdin=subprocess.DEVNULL)
        if r.returncode != 0:
            raise RuntimeError("manifest rc=%d %s" % (r.returncode, r.stderr.strip()[:200]))
        return r.stdout

    def rsync_fetch(self, paths):
        if not paths:
            return 0
        n = self.par if len(paths) > 500 else 1
        opts = ["-a", "--numeric-ids"] + (["--chown=:%d" % self.gid] if self.gid is not None else [])
        procs = []
        for i in range(n):
            with tempfile.NamedTemporaryFile("w", delete=False) as f:
                f.write("\n".join(p.lstrip("/") for p in paths[i::n]) + "\n")
                lst = f.name
            procs.append((lst, subprocess.Popen(
                ["rsync"] + opts + ["--files-from=" + lst, "-e", self.cfg.ssh_e(),
                                    self.cfg.source_dest() + ":/", "/"],
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True)))
        worst = 0
        for lst, p in procs:
            err = p.communicate()[1]
            os.unlink(lst)
            if p.returncode not in (0, 23, 24):     # 23/24: a file vanished (renamed meanwhile) - next run
                self.log("rsync rc=%d %s" % (p.returncode, err.strip()[:300]))
                worst = p.returncode
        return worst

    def fetch_headers(self, paths):
        if not paths:
            return
        p = subprocess.Popen(self.cfg.ssh_base()[:1] + ["-C"] + self.cfg.ssh_base()[1:] + ["msb-headers"],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

        def feed():
            try:
                p.stdin.write(("\n".join(paths) + "\n").encode())
                p.stdin.close()
            except OSError:
                pass
        threading.Thread(target=feed, daemon=True).start()
        with tarfile.open(fileobj=p.stdout, mode="r|") as tar:
            for m in tar:
                if m.isfile():
                    yield "/" + m.name, tar.extractfile(m).read(), m.mtime
        p.wait(timeout=3600)

    # ---------------------------------------------------------------- local helpers
    def _own(self, path, uid, gid=None):
        if os.name != "nt" and os.geteuid() == 0:
            os.chown(path, uid, self.gid if self.gid is not None else (gid if gid is not None else -1))

    def account_of(self, box):
        p = box
        while p and p != "/":
            if p in self.accounts:
                return p
            p = os.path.dirname(p)
        return None

    def ensure_box(self, box):
        """box + cur/new/tmp exist; a missing account/folder dir is created with the source's owner."""
        acc = self.account_of(box)
        if not os.path.isdir(box):
            if not acc:
                return False
            _, uid, gid = self.accounts[acc]
            missing, p = [], box
            while not os.path.isdir(p):
                missing.append(p)
                p = os.path.dirname(p)
            for d in reversed(missing):
                os.mkdir(d, 0o700)
                self._own(d, uid, gid)
        st = os.stat(box)
        for sub in ("cur", "new", "tmp"):
            d = os.path.join(box, sub)
            if not os.path.isdir(d):
                os.mkdir(d, 0o700)
                self._own(d, st.st_uid, st.st_gid)
        return True

    def make_stub(self, path, header, mtime):
        eol = b"\r\n" if b"\r\n" in header[:2000] else b"\n"
        out, skipping = [], False
        for line in header.replace(b"\r\n", b"\n").split(b"\n"):
            if not line:
                continue
            if line[:1] in (b" ", b"\t"):
                if not skipping:
                    out.append(line)
                continue
            skipping = line.lower().startswith(DROP)
            if not skipping:
                out.append(line)
        out += [b"Content-Type: text/plain; charset=utf-8", b"Content-Transfer-Encoding: 8bit",
                b"X-Maildir-Standby-Stub: 1", b""]
        data = eol.join(out) + eol + self.note.encode().replace(b"\n", eol)
        box = os.path.dirname(os.path.dirname(path))
        if not self.ensure_box(box):
            return False
        tmp = os.path.join(box, "tmp", os.path.basename(path) + ".stub.%d" % os.getpid())
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
        st = os.stat(box)
        self._own(path, st.st_uid, st.st_gid)
        os.chmod(path, STUB_MODE)
        os.utime(path, (mtime, mtime))
        return True

    def convert_to_stub(self, path):
        st = os.stat(path)
        with open(path, "rb") as f:
            head = f.read(65536)
        for sep in (b"\r\n\r\n", b"\n\n"):
            i = head.find(sep)
            if i >= 0:
                head = head[:i + len(sep)]
                break
        return self.make_stub(path, head, st.st_mtime)

    def scan_local(self):
        """path -> (is_stub, mtime) for every local message file in the known accounts."""
        res = {}
        for acc in self.accounts:
            if not os.path.isdir(acc):
                continue
            boxes = [acc] + [e.path for e in os.scandir(acc) if e.name.startswith(".")
                             and e.is_dir(follow_symlinks=False) and not is_skipped(e.name, self.skip)]
            for b in boxes:
                if not self.dry:
                    # index files from a test/failover would hand out NEW UIDs; without them Dovecot
                    # rebuilds from the source's dovecot-uidlist = the same UIDs
                    for e in os.scandir(b):
                        if e.name.startswith(("dovecot.index", "dovecot.list.index")) and e.is_file():
                            try:
                                os.unlink(e.path)
                            except FileNotFoundError:
                                pass
                for sub in ("cur", "new"):
                    d = os.path.join(b, sub)
                    if not os.path.isdir(d):
                        continue
                    for e in os.scandir(d):
                        try:
                            s = e.stat(follow_symlinks=False)
                        except FileNotFoundError:
                            continue
                        res[e.path.replace(os.sep, "/")] = ((s.st_mode & 0o777) == STUB_MODE, s.st_mtime)
        return res

    # ---------------------------------------------------------------- main
    def parse(self, text):
        R, O, S = set(), set(), set()
        for line in text.split("\n"):
            f = line.split("\t")
            if f[0] == "A" and len(f) == 5 and f[1].startswith("/"):
                self.accounts[f[1]] = (f[2], int(f[3]), int(f[4]))
            elif f[0] in ("R", "O", "S") and len(f) == 2 and f[1].startswith("/"):
                {"R": R, "O": O, "S": S}[f[0]].add(f[1])
        # paths must stay inside the announced accounts
        ok = lambda p: self.account_of(os.path.dirname(p)) is not None   # noqa: E731
        return {p for p in R if ok(p)}, {p for p in O if ok(p)}, {p for p in S if ok(p)}

    def save_accounts(self):
        with open(os.path.join(self.st, "accounts.tsv.tmp"), "w") as f:
            for path, (email, uid, gid) in sorted(self.accounts.items()):
                f.write("%s\t%s\t%d\t%d\n" % (path, email, uid, gid))
        os.replace(os.path.join(self.st, "accounts.tsv.tmp"), os.path.join(self.st, "accounts.tsv"))

    def plan(self, R, O, loc):
        by_key = {}
        for p in loc:
            by_key.setdefault(msg_key(p), []).append(p)
        rename, unstub, fetch, convert, need_stub, delete, used = [], [], [], [], [], [], set()

        def same_key(rp, want_full):
            for lp in by_key.get(msg_key(rp), []):
                if lp != rp and lp not in used and (not want_full or not loc[lp][0]):
                    return lp
            return None

        for rp in sorted(R):
            if rp in loc and not loc[rp][0]:
                used.add(rp)
                continue
            if rp in loc:                                   # a stub where a full copy is due now
                unstub.append(rp); used.add(rp); fetch.append(rp)
                continue
            src = same_key(rp, True)
            if src:
                rename.append((src, rp)); used.add(src)
                continue
            stub = same_key(rp, False)
            if stub:
                unstub.append(stub); used.add(stub)
            fetch.append(rp)
        for rp in sorted(O):
            if rp in loc:
                used.add(rp)
                if not loc[rp][0]:
                    convert.append(rp)
                continue
            src = same_key(rp, False)
            if src:
                rename.append((src, rp)); used.add(src)
                if not loc[src][0]:
                    convert.append(rp)
                continue
            if len(need_stub) < self.stub_batch:
                need_stub.append(rp)
        for lp, (stub, mtime) in loc.items():
            if lp in used:
                continue
            if self.full:
                delete.append(lp)                           # gone on the source (any age)
            elif not stub:
                (convert if mtime < self.since else delete).append(lp)
        return rename, unstub, fetch, convert, need_stub, delete

    def run(self):
        os.makedirs(self.st, exist_ok=True)
        if os.path.exists(os.path.join(self.st, "FAILOVER")):
            self.log("mirror skipped: FAILOVER flag present")
            return 0
        if os.name != "nt":
            import fcntl
            self._lock = open("/run/msb-mirror.lock", "w")
            try:
                fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return 0
        t0 = time.time()
        try:
            R, O, S = self.parse(self.get_manifest())
        except Exception as e:                              # noqa: BLE001
            self.log("mirror FAILED: %s" % e)
            return 1
        n = len(R) + len(O)
        count_file = os.path.join(self.st, "full.count" if self.full else "manifest.count")
        if not self.only:
            prev = int(open(count_file).read()) if os.path.exists(count_file) else 0
            ratio = self.cfg.getfloat("standby", "min_manifest_ratio")
            if not self.accounts or (prev and n < prev * ratio):
                self.log("mirror ABORTED: manifest has %d messages, previous %d (too small)" % (n, prev))
                return 1
            if not self.dry:
                self.save_accounts()
        loc = self.scan_local()
        rename, unstub, fetch, convert, need_stub, delete = self.plan(R, O, loc)
        if self.dry:
            print("%s: R %d O %d small %d; rename %d, fetch %d, convert %d, new stubs %d, delete %d, unstub %d"
                  % ("full" if self.full else "recent", len(R), len(O), len(S), len(rename), len(fetch),
                     len(convert), len(need_stub), len(delete), len(unstub)))
            return 0
        renamed = 0
        for src, dst in rename:
            try:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                os.rename(src, dst)
                renamed += 1
            except OSError as e:
                self.log("rename failed %s: %s" % (src, e))
                if dst in R:
                    fetch.append(dst)
        for p in unstub:
            try:
                os.unlink(p)
            except FileNotFoundError:
                pass
        for acc in self.accounts:
            self.ensure_box(acc)
        rc_small = self.rsync_fetch(sorted(S))              # uidlists/maildirfolder first
        rc_fetch = self.rsync_fetch(sorted(set(fetch)))
        for b in {msg_key(p)[0] for p in R | O}:
            self.ensure_box(b)
        converted = stubbed = deleted = 0
        for p in convert:
            try:
                converted += bool(self.convert_to_stub(p))
            except OSError as e:
                self.log("convert failed %s: %s" % (p, e))
        try:
            for rp, hdr, mtime in self.fetch_headers(need_stub):
                if rp in O and self.make_stub(rp, hdr, mtime):
                    stubbed += 1
        except Exception as e:                              # noqa: BLE001
            self.log("stub headers failed: %s" % e)
        for p in delete:
            if is_msg_path(p):
                try:
                    os.unlink(p)
                    deleted += 1
                except FileNotFoundError:
                    pass
        ok = rc_small in (0, 23, 24) and rc_fetch in (0, 23, 24)
        if not self.only:
            open(count_file, "w").write(str(n))
            if ok:
                open(os.path.join(self.st, "mail.ok"), "w").write(str(int(time.time())))
                if self.full and len(need_stub) < self.stub_batch:
                    open(os.path.join(self.st, "full.ok"), "w").write(str(int(time.time())))
        self.log("mirror%s%s: accounts %d R %d O %d, fetched %d, renamed %d, stubbed %d, converted %d, "
                 "deleted %d, %s%ds" % (" full" if self.full else "", " " + self.only if self.only else "",
                                        len(self.accounts), len(R), len(O), len(set(fetch)), renamed, stubbed,
                                        converted, deleted,
                                        "more stubs pending, " if len(need_stub) >= self.stub_batch else "",
                                        time.time() - t0))
        return 0 if ok else 1


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    only = [a for a in argv if not a.startswith("--")]
    return Mirror(Config(), full="--full" in argv, dry="--dry" in argv, only=only[0] if only else None).run()


if __name__ == "__main__":
    sys.exit(main())
