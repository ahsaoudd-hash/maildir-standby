"""Configuration: one INI file, default /etc/maildir-standby/standby.conf (env MSB_CONFIG overrides).

Both servers read the same file format; each side only uses the sections it needs.
"""
import configparser
import os

DEFAULT_PATH = "/etc/maildir-standby/standby.conf"

DEFAULTS = {
    "general": {
        "days": "30",
        "state_dir": "/var/lib/maildir-standby",
        "log_file": "/var/log/maildir-standby.log",
        "skip_folders": "Trash, Junk, Spam, Deleted Messages, Deleted Items, Junk E-mail, Junk Email",
        "stub_note_file": "",
    },
    "source": {
        "host": "",
        "port": "22",
        "user": "root",
        "key": "/etc/maildir-standby/source_key",
        "known_hosts": "/etc/maildir-standby/source_known_hosts",
        "adapter": "hestia",
        "view_dir": "/srv/maildir-standby/view",
        "max_import_size_mb": "100",
    },
    "standby": {
        "mail_group": "",
        "parallel": "4",
        "stub_batch": "20000",
        "uid_gap": "1000",
        "min_manifest_ratio": "0.7",
    },
    "sync": {
        "extra_paths": "",
        "exclude": "",
        "post_commands": "",
    },
}

DEFAULT_NOTE = (
    "This message is older than {days} days. While the backup mail server is active only the last "
    "{days} days are fully available here; the complete message (with attachments) comes back when "
    "normal service is restored.\n"
)


class Config:
    def __init__(self, path=None):
        self.path = path or os.environ.get("MSB_CONFIG") or DEFAULT_PATH
        self.cp = configparser.ConfigParser(interpolation=None)
        self.cp.read_dict(DEFAULTS)
        if os.path.exists(self.path):
            with open(self.path, encoding="utf-8") as f:
                self.cp.read_file(f)

    # ---- generic access
    def get(self, section, key, fallback=None):
        return self.cp.get(section, key, fallback=fallback)

    def getint(self, section, key, fallback=None):
        return self.cp.getint(section, key, fallback=fallback)

    def getfloat(self, section, key, fallback=None):
        return self.cp.getfloat(section, key, fallback=fallback)

    def getlist(self, section, key, sep=","):
        raw = self.cp.get(section, key, fallback="") or ""
        if sep == "\n":
            return [x.strip() for x in raw.splitlines() if x.strip()]
        return [x.strip() for x in raw.split(sep) if x.strip()]

    def section(self, name):
        return dict(self.cp.items(name)) if self.cp.has_section(name) else {}

    # ---- frequently used values
    @property
    def days(self):
        return self.getint("general", "days")

    @property
    def state_dir(self):
        return self.get("general", "state_dir")

    @property
    def log_file(self):
        return self.get("general", "log_file")

    @property
    def skip_folders(self):
        """Maildir++ folder names (with the leading dot) that are never copied in either direction."""
        return tuple("." + n for n in self.getlist("general", "skip_folders"))

    def stub_note(self):
        p = self.get("general", "stub_note_file")
        text = DEFAULT_NOTE
        if p and os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                text = f.read()
        return text.replace("{days}", str(self.days))

    def ssh_base(self):
        """ssh argv (without the remote command) for the standby -> source connection."""
        return [
            "ssh", "-p", self.get("source", "port"),
            "-i", self.get("source", "key"),
            "-o", "UserKnownHostsFile=" + self.get("source", "known_hosts"),
            "-o", "BatchMode=yes", "-o", "ConnectTimeout=20",
            "%s@%s" % (self.get("source", "user"), self.get("source", "host")),
        ]

    def ssh_e(self):
        """The -e value for rsync (same as ssh_base without the destination)."""
        return " ".join(self.ssh_base()[:-1])

    def source_dest(self):
        return "%s@%s" % (self.get("source", "user"), self.get("source", "host"))
