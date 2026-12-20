"""Path checks for everything the standby sends to the source: a path is accepted only if it is a
message file (or a uidnext mark) inside a mailbox the adapter knows. No panel-specific regexes."""
import re

REST = re.compile(r"(?:(\.[^/\x00]+)/)?(cur|new)/([^/\x00]+)")
MARK = re.compile(r"(?:(\.[^/\x00]+)/)?dovecot-standby-uidnext")


class PathGuard:
    def __init__(self, accounts, skip):
        self.by_path = {a.path.rstrip("/"): a for a in accounts}
        self.skip = skip

    def _split(self, path, rx):
        if "\x00" in path or "/../" in path or "/./" in path or path.endswith(("/..", "/.")):
            return None
        # account dirs never contain '/cur/' etc., so try every '/'-prefix from the longest one down
        p = path
        while True:
            p = p.rpartition("/")[0]
            if not p:
                return None
            acc = self.by_path.get(p)
            if acc:
                m = rx.fullmatch(path[len(p) + 1:])
                if not m:
                    return None
                folder = m.group(1)
                if folder and any(folder == s or folder.startswith(s + ".") for s in self.skip):
                    return None
                return (acc, folder) + m.groups()[1:]

    def message(self, path):
        """(account, folder or None, 'cur'|'new', file name) or None."""
        return self._split(path, REST)

    def uidnext_mark(self, path):
        """(account, folder or None) or None."""
        return self._split(path, MARK)
