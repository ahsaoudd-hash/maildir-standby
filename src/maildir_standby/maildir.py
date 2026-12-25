"""Maildir helpers shared by both sides."""
import base64
import bz2
import gzip
import os
import re
import time
import zlib

STUB_MODE = 0o400            # stubs are the only message files with this exact mode
SMALL_FILES = ("maildirfolder", "subscriptions", "dovecot-keywords", "dovecot-uidlist")
HEADER_SEPS = (b"\r\n\r\n", b"\n\n")
MAX_HEADER = 65536
# Dovecot's zlib / mail_compress plugin stores whole messages compressed; it detects them by these bytes too
PACKED = ((b"\x1f\x8b", gzip.open), (b"BZh", bz2.open), (b"\x28\xb5\x2f\xfd", None), (b"Dovecot-LZ4", None))
NO_HEADER = b"Subject: (old message, compressed on the main server)\n\n"


def log(cfg, msg):
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n"
    try:
        with open(cfg.log_file, "a", encoding="utf-8") as f:
            f.write(line)
    except OSError:
        pass


def base_name(fname):
    """Maildir file name without its info part ('1696.M1.host:2,S' -> '1696.M1.host')."""
    if ":2," in fname:
        return fname.split(":2,", 1)[0]
    return fname.split(":", 1)[0]


def msg_key(path):
    """(mailbox dir, base name) - identifies a message across flag changes and new/ -> cur/ moves."""
    box_sub, _, name = path.rpartition("/")
    box = box_sub.rpartition("/")[0]
    return box, base_name(name)


def is_msg_path(p):
    return "/cur/" in p or "/new/" in p


def utf7_decode(name):
    """Folder names on disk are modified UTF-7 (RFC 3501); doveadm takes and prints UTF-8."""
    def part(m):
        if not m.group(1):
            return "&"
        b = m.group(1).replace(",", "/")
        return base64.b64decode(b + "=" * (-len(b) % 4)).decode("utf-16-be")
    try:
        return re.sub(r"&([^-]*)-", part, name)
    except ValueError:
        return name


def is_skipped(folder_name, skip):
    """folder_name is a maildir++ dir name like '.Trash' or '.Trash.Old'."""
    return any(folder_name == s or folder_name.startswith(s + ".") for s in skip)


def boxes_of(account, skip):
    """The INBOX dir of an account plus its maildir++ folders, except skipped ones."""
    yield account
    try:
        entries = sorted(os.scandir(account), key=lambda e: e.name)
    except OSError:
        return
    for e in entries:
        if e.name.startswith(".") and e.name not in (".", "..") and e.is_dir(follow_symlinks=False) \
                and not is_skipped(e.name, skip):
            yield e.path


def read_header(f):
    """Bytes of f up to and including the first blank line (or what was read when there is none)."""
    data = f.read(MAX_HEADER)
    ends = [data.find(s) + len(s) for s in HEADER_SEPS if data.find(s) >= 0]
    return data[:min(ends)] if ends else data


def message_header(path):
    """The header of a message file, also when the file is compressed (gz, bz2). For other compressions
    and damaged files a placeholder: the message must still exist on the standby to keep its UID."""
    with open(path, "rb") as f:
        magic = f.read(16)
        f.seek(0)
        for start, opener in PACKED:
            if magic.startswith(start):
                if opener is None:
                    return NO_HEADER
                try:
                    with opener(f, "rb") as z:
                        return read_header(z)
                except (OSError, EOFError, zlib.error):
                    return NO_HEADER
        return read_header(f)


def saved_before(name, since):
    """True/False from the maildir name's leading timestamp, None if the name has none."""
    dot = name.find(".")
    if dot <= 0:
        return None
    try:
        return int(name[:dot]) < since
    except ValueError:
        return None
