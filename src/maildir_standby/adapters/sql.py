"""Read-only queries through the panel's own database client (no Python database driver needed)."""
import re
import subprocess

_ESC = {"n": "\n", "t": "\t", "0": "\0", "\\": "\\"}


def _unescape(s):
    return re.sub(r"\\(.)", lambda m: _ESC.get(m.group(1), m.group(1)), s)


def query(opts, database, sql):
    """Rows as lists of strings; NULL becomes ''. Any failure stops the program: a partial account
    list must never reach the standby."""
    db = opts.get("database", database)
    if opts.get("engine", "mysql") == "pgsql":
        argv = ["runuser", "-u", opts.get("pg_user", "postgres"), "--", "psql", "-X", "-q", "-d", db, "-c",
                "COPY (%s) TO STDOUT" % sql]
        null = "\\N"
    else:
        argv = [opts.get("client", "mysql")]
        if opts.get("defaults_file"):               # must be the first option
            argv.append("--defaults-extra-file=" + opts["defaults_file"])
        argv += ["--batch", "--skip-column-names", "--default-character-set=utf8mb4", db, "-e", sql]
        null = "NULL"
    try:
        r = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", timeout=120,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise SystemExit("database query failed: %s" % e)
    if r.returncode != 0:
        raise SystemExit("database query failed: %s" % r.stderr.strip()[:300])
    return [["" if c == null else _unescape(c) for c in line.split("\t")]
            for line in r.stdout.split("\n") if line]
