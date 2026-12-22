"""Account-scoped records of posts observed on a visible Following timeline."""

from contextlib import closing
import os
from pathlib import Path
import re
import sqlite3
import time
from urllib.parse import urlsplit


HANDLE = re.compile(r"[A-Za-z0-9_]{1,15}")
STATUS_PATH = re.compile(
    r"/(?:(?P<handle>[A-Za-z0-9_]{1,15})/status|i/(?:web/)?status)/"
    r"(?P<id>[1-9][0-9]{0,18})(?:/(?:photo|video)/[1-4])?/?"
)
HOSTS = {"x.com", "www.x.com", "twitter.com", "www.twitter.com", "mobile.twitter.com"}
MAX_PAGE = 100
MAX_TEXT = 25_000


class FeedError(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def valid_post_ids(ids):
    return (isinstance(ids, list) and len(ids) <= MAX_PAGE
            and all(isinstance(key, str) and re.fullmatch(r"[1-9][0-9]{0,18}", key) for key in ids)
            and len(set(ids)) == len(ids))


def _account(value):
    if not isinstance(value, str):
        raise FeedError("x_identity_invalid")
    value = value.removeprefix("@")
    if not HANDLE.fullmatch(value) and not re.fullmatch(r"[1-9][0-9]{0,18}", value):
        raise FeedError("x_identity_invalid")
    return value.lower()


def _link(url):
    if (not isinstance(url, str) or len(url) > 4096 or not url.isascii()
            or re.search(r"[\s\\\x00-\x1f\x7f]", url)):
        raise FeedError("x_post_invalid")
    try:
        parts = urlsplit(url)
    except ValueError:
        raise FeedError("x_post_invalid") from None
    match = STATUS_PATH.fullmatch(parts.path)
    if parts.scheme != "https" or parts.netloc.lower() not in HOSTS or not match:
        raise FeedError("x_post_invalid")
    from_url = (match["handle"] or "").lower()
    # /i/status/123 is the account-neutral permalink, not a post by @i.
    if parts.path.startswith("/i/status/"):
        from_url = ""
    return match["id"], from_url


def _url(post_id, author):
    return f"https://x.com/{author or 'i/web'}/status/{post_id}"


def _post(raw):
    if not isinstance(raw, dict) or not isinstance(raw.get("author", ""), str):
        raise FeedError("x_post_invalid")
    post_id, from_url = _link(raw.get("url"))
    if "id" in raw and raw["id"] != post_id:
        raise FeedError("x_post_invalid")
    author = raw.get("author", "").removeprefix("@").lower()
    if author and (not HANDLE.fullmatch(author) or from_url and author != from_url):
        raise FeedError("x_post_invalid")
    text = raw.get("text", "")
    if (not isinstance(text, str) or len(text) > MAX_TEXT
            or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff]", text)):
        raise FeedError("x_post_invalid")
    kind, reposter, quote = raw.get("kind"), raw.get("repostedBy"), raw.get("quotedUrl")
    if kind not in (None, "post", "quote", "repost"):
        raise FeedError("x_post_invalid")
    if reposter is not None:
        if not isinstance(reposter, str) or kind != "repost" or not HANDLE.fullmatch(reposter.removeprefix("@")):
            raise FeedError("x_post_invalid")
        reposter = reposter.removeprefix("@").lower()
    if quote is not None:
        quoted_id, quoted_author = _link(quote)
        if quoted_id == post_id:
            raise FeedError("x_post_invalid")
        quote = _url(quoted_id, quoted_author)
    return post_id, author or from_url, text.replace("\r\n", "\n").replace("\r", "\n").strip(), kind, reposter, quote


def _has_table(db, name):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


# An early isolated prototype also accepted manually shared posts. Only migrate actual
# Following observations and text attributed to that timeline; retain its original table.
LEGACY = """SELECT account,id,author,CASE WHEN text_source='following' THEN text ELSE '' END AS text,
            first_seen,NULL AS kind,NULL AS reposted_by,NULL AS quoted_url,rowid AS sequence
            FROM x_read_post WHERE following=1"""


def _init(db):
    if _has_table(db, "x_following_post"):
        return
    db.execute("""CREATE TABLE x_following_post(
        account TEXT NOT NULL, id TEXT NOT NULL, author TEXT NOT NULL, text TEXT NOT NULL,
        first_seen INTEGER NOT NULL, kind TEXT, reposted_by TEXT, quoted_url TEXT, PRIMARY KEY(account,id))
    """)
    if _has_table(db, "x_read_post"):
        db.execute("""INSERT INTO x_following_post
            SELECT account,id,author,text,first_seen,kind,reposted_by,quoted_url FROM (""" + LEGACY + ") ORDER BY sequence")
    db.execute("CREATE INDEX x_following_recent ON x_following_post(account,first_seen DESC)")


def save_following_snapshot(database, expected_account, snapshot):
    """Validate the entire visible page before atomically merging it into this account's history."""
    account = _account(expected_account)
    if not isinstance(snapshot, dict) or snapshot.get("following") is not True:
        raise FeedError("x_following_unconfirmed")
    if _account(snapshot.get("account")) != account:
        raise FeedError("x_identity_mismatch")
    raw = snapshot.get("posts")
    if not isinstance(raw, list) or len(raw) > MAX_PAGE:
        raise FeedError("x_post_invalid")
    posts = [_post(item) for item in raw]
    added = 0
    now = int(time.time())
    path = Path(database)
    try:
        # The caller supplies its private state directory. Create the SQLite
        # file owner-only even if the service has a permissive default umask.
        fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
        os.close(fd)
        with closing(sqlite3.connect(path, timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            _init(db)
            # Snapshots are newest first. Keep caller order for equal timestamps.
            for post_id, author, text, kind, reposter, quote in reversed(posts):
                inserted = db.execute("""
                    INSERT INTO x_following_post(account,id,author,text,first_seen,kind,reposted_by,quoted_url)
                    VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(account,id) DO NOTHING
                """, (account, post_id, author, text, now, kind, reposter, quote))
                if inserted.rowcount:
                    added += 1
                    continue
                # The canonical author owns the text. A repost label describes why the
                # reader saw it; preserve that evidence if a later view omits the label.
                db.execute("""
                    UPDATE x_following_post SET author=COALESCE(NULLIF(?,''),author),
                        text=CASE WHEN length(?)>length(text) AND substr(?,1,length(text))=text THEN ? ELSE text END,
                        kind=CASE WHEN kind='repost' THEN kind ELSE COALESCE(?,kind) END,
                        reposted_by=COALESCE(reposted_by,?), quoted_url=COALESCE(quoted_url,?)
                    WHERE account=? AND id=?
                """, (author, text, text, text, kind, reposter, quote, account, post_id))
            total = db.execute("SELECT count(*) FROM x_following_post WHERE account=?", (account,)).fetchone()[0]
            return {"account": account, "observed": len(posts), "added": added, "total": total}
    except (OSError, sqlite3.Error):
        raise FeedError("x_storage") from None


def _read_history(database, account, clause, parameters):
    path = Path(database)
    if not path.exists():
        return []
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
            # A process may have stopped after creating the file and before its
            # first committed schema. In that state there is no reading history.
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            if _has_table(db, "x_following_post"):
                source = "SELECT *,rowid AS sequence FROM x_following_post"
            elif _has_table(db, "x_read_post"):
                source = LEGACY
            else:
                return []
            rows = db.execute("SELECT id,author,text,first_seen AS firstSeen,kind,reposted_by AS repostedBy,"
                              "quoted_url AS quotedUrl FROM (" + source + ") WHERE account=? " + clause,
                              (account, *parameters))
            return [{**{k: value for k, value in dict(row).items() if value is not None},
                     "url": _url(row["id"], row["author"])} for row in rows]
    except (OSError, sqlite3.Error):
        raise FeedError("x_storage") from None


def recent_posts(database, account, limit=20):
    account = _account(account)
    if type(limit) is not int or not 1 <= limit <= MAX_PAGE:
        raise FeedError("x_limit_invalid")
    return _read_history(database, account, "ORDER BY first_seen DESC,sequence DESC LIMIT ?", (limit,))


def posts_by_ids(database, account, ids):
    """Restore each observed ID once, in checkpoint order, including older observations."""
    account = _account(account)
    if (not isinstance(ids, list) or len(ids) > MAX_PAGE
            or any(not isinstance(key, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", key) for key in ids)):
        raise FeedError("x_selection_unconfirmed")
    if not ids:
        return []
    unique_ids = list(dict.fromkeys(ids))
    placeholders = ",".join("?" for _ in unique_ids)
    rows = _read_history(database, account, f"AND id IN ({placeholders})", unique_ids)
    by_id = {row["id"]: row for row in rows}
    try:
        return [by_id[key] for key in unique_ids]
    except KeyError:
        raise FeedError("x_selection_unconfirmed") from None
