"""Project saved X login metadata without starting QQ or contacting X."""

from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import re
import stat
import subprocess


APP_DATA = Path("/mnt/elysium-data/applications/elysium.chat")
CHAT_SOCKET = Path("/var/run/elysium-chat/control.sock")
WORKER_UID = 10001
HANDLE = re.compile(r"[A-Za-z0-9_]{1,15}")


@contextmanager
def open_directory(path, owner, *, parent=None):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        info = os.fstat(fd)
        if (info.st_uid != owner or info.st_gid != owner or stat.S_IMODE(info.st_mode) != 0o700
                or parent is not None and info.st_dev != os.fstat(parent).st_dev):
            raise OSError("Unexpected account data directory")
        yield fd
    finally:
        os.close(fd)


def verified_app(fd):
    name = subprocess.check_output(
        ["/usr/sbin/elysiumd", "--application-data-directory", "elysium.chat"],
        timeout=3, stderr=subprocess.DEVNULL,
    ).strip()
    opened = os.fstat(fd)
    current = APP_DATA.stat(follow_symlinks=False)
    if name != os.fsencode(APP_DATA) or (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino):
        raise OSError("Unverified application data")


def saved_status(database_uri, sqlite, *, immutable=False):
    uri = database_uri + ("?mode=ro&immutable=1" if immutable else "?mode=ro")
    with closing(sqlite.connect(uri, uri=True, timeout=0.2)) as connection:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("PRAGMA trusted_schema=OFF")
        connection.execute("BEGIN")
        if not connection.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='chat_website'").fetchone():
            return {"status": "idle"}
        rows = connection.execute(
            "SELECT CASE WHEN typeof(username)='text' AND length(username) BETWEEN 1 AND 15 "
            "THEN username END FROM chat_website LIMIT 2"
        ).fetchall()
    if not rows:
        return {"status": "idle"}
    handle = rows[0][0]
    if len(rows) != 1 or not isinstance(handle, str) or not HANDLE.fullmatch(handle):
        return {"status": "unavailable"}
    return {"status": "saved", "username": handle}


def safe_file(directory, name):
    try:
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return False
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != WORKER_UID
            or info.st_dev != os.fstat(directory).st_dev or info.st_mode & 0o022):
        raise OSError("Unexpected account database file")
    return True


def stored_status(app, *, stopped):
    try:
        with open_directory("qq-runtime", 0, parent=app) as runtime:
            with open_directory("messages", WORKER_UID, parent=runtime) as directory:
                if not safe_file(directory, "chat.sqlite"):
                    return {"status": "idle" if stopped else "unavailable"}
                wal = safe_file(directory, "chat.sqlite-wal")
                shared = safe_file(directory, "chat.sqlite-shm")
                journal = safe_file(directory, "chat.sqlite-journal")
                if wal and not shared:
                    # SQLite would have to create the WAL index to read this state.
                    return {"status": "unavailable"}
                import sqlite3

                # The legacy application's parent is root-private. Enter only the
                # pinned database directory with the owner UID before parsing it.
                os.fchdir(directory)
                os.chroot(".")
                os.chdir("/")
                os.setgroups([])
                os.setgid(WORKER_UID)
                os.setuid(WORKER_UID)
                try:
                    # The path inside this directory is fixed. Path.as_uri()
                    # imports urllib lazily on Python 3.13, after chroot.
                    return saved_status("file:///chat.sqlite", sqlite3, immutable=stopped and not (wal or shared or journal))
                except sqlite3.Error:
                    return {"status": "unavailable"}
    except FileNotFoundError:
        return {"status": "idle" if stopped else "unavailable"}


def overview():
    try:
        try:
            CHAT_SOCKET.lstat()
        except FileNotFoundError:
            stopped = True
        else:
            stopped = False
        with open_directory(APP_DATA, 0) as app:
            verified_app(app)
            result = stored_status(app, stopped=stopped)
        if stopped and result["status"] != "unavailable":
            result["running"] = False
        return result
    except (ImportError, OSError, subprocess.SubprocessError):
        return {"status": "unavailable"}


if __name__ == "__main__":
    print(json.dumps(overview(), separators=(",", ":")))
