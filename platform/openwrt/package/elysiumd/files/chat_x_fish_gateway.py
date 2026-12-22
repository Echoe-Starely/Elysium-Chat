"""Select, write and retrieve X diaries for the authenticated Chat management worker."""
import asyncio
import base64
import binascii
from contextlib import contextmanager
import json
import os
import re
import time

from chat_bili_fish import settings_value
from chat_bili_fish_model import FishError
import chat_x_feed as feed
import chat_x_fish_diary as diary
import chat_x_fish_schedule as following


MAX_FRAME = 14 * 1024


class ReaderIdentity:
    """Short-lived identity from the router's reader or account service."""
    def __init__(self):
        self.status = "unavailable"
        self.account = None
        self.saved_identity = None
        self.fresh_until = 0

    def signed_in(self, account):
        return self.status == "authorized" and self.account == account and time.monotonic() < self.fresh_until

    def operate(self, request, now):
        op = request["op"]
        if now >= self.fresh_until:
            self.status, self.account = "unavailable", None
        if op == "presence":
            state = request.get("state")
            account = request.get("account")
            reading = request.get("readingToken")
            if (request.keys() - {"op","state","account","readingToken"}
                    or state not in ("signed_in","signed_out","unknown")
                    or (state == "signed_in" and (not isinstance(account,str) or
                        not re.fullmatch(r"[a-z0-9_]{1,15}", account) or account == "x_public_review"))
                    or (state != "signed_in" and account is not None)
                    or ("readingToken" in request and (state != "signed_in" or not isinstance(reading,str)
                        or not re.fullmatch(r"[a-f0-9]{32}", reading)))):
                raise ValueError("invalid reader observation")
            self.status = "authorized" if state == "signed_in" else state
            self.account = account
            self.fresh_until = now + 35
            return {"status":"ack"}
        if request != {"op":"account"}:
            raise ValueError("invalid reader identity operation")
        return {"status":self.status, **({"account":self.account} if self.account else {})}


def _init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS x_fish_selection(
        account TEXT NOT NULL, id TEXT NOT NULL, material TEXT NOT NULL,
        prefs TEXT NOT NULL, PRIMARY KEY(account,id))""")


def _frames(items):
    if not isinstance(items, list) or len(items) > 3:
        raise ValueError("invalid frame list")
    result = []
    for item in items:
        if (not isinstance(item, dict) or item.keys() != {"at", "jpegBase64"}
                or not isinstance(item["jpegBase64"], str)
                or len(item["jpegBase64"]) > 4 * ((MAX_FRAME + 2) // 3)):
            raise ValueError("invalid frame")
        try:
            image = base64.b64decode(item["jpegBase64"], validate=True)
        except (ValueError, binascii.Error):
            raise ValueError("invalid image") from None
        if len(image) > MAX_FRAME:
            raise ValueError("invalid image")
        result.append({"at": item["at"], "jpeg": image})
    diary._positions(result)
    return result


@contextmanager
def _round_lock(database, operation):
    # The OS releases this lock if the worker dies while waiting for the model.
    fd = os.open(str(database) + "." + operation + "-lock", os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise FishError("x_fish_busy") from None
        yield
    finally:
        os.close(fd)


async def operate(database, request, profile, *, fish=None, select=diary.select_post, write=diary.write_diary):
    if isinstance(request, dict) and request.get("op") in ("select", "write") and request.get("token"):
        with _round_lock(database, request["op"]):
            if fish is None or not isinstance(request["token"], str):
                return await _operate(database, request, profile, fish=fish, select=select, write=write)
            if fish.active is not None:
                raise FishError("x_fish_busy")
            operation = (request["op"], request["token"])
            fish.following_operations.add(operation)
            try:
                result = await _operate(database, request, profile, fish=fish, select=select, write=write)
                fish.following_activity = (request["token"], fish.now() + following.READER_IDLE_TIMEOUT)
                return result
            finally:
                fish.following_operations.discard(operation)
    return await _operate(database, request, profile, fish=fish, select=select, write=write)


async def _operate(database, request, profile, *, fish=None, select, write):
    if not isinstance(request, dict):
        raise ValueError("invalid X fish operation")
    op = request.get("op")
    now = fish.now if fish is not None else time.time
    if op in ("configure", "preferences", "journal", "progress", "claim", "finish", "presence", "account") and fish is None:
        raise FishError("x_storage")
    if op in ("presence", "account"):
        if fish.x_browser is None:
            fish.x_browser = ReaderIdentity()
        browser = fish.x_browser
        previous_account = browser.account
        result = browser.operate(request, time.monotonic())
        if op == "account" and browser.status == "authorized":
            reading = following.has_active_reading(database, fish, int(now()), account=browser.account)
            if reading is not None:
                result["reading"] = reading
        if op == "presence" and (browser.status == "signed_out" or
                                 (previous_account is not None and previous_account != browser.account)):
            fish.following_ready = None
            fish.following_activity = None
        if op == "presence" and browser.status in ("authorized", "signed_out"):
            identity = (browser.status, browser.account)
            if identity != browser.saved_identity:
                following.observe_memory_account(database, browser.account)
                browser.saved_identity = identity
            if request.get("readingToken") and fish.active is None:
                following.observe_reading_progress(database, fish, browser.account, request["readingToken"], int(now()))
        return result
    if op == "configure" and not request.keys() - {"op", "enabled"}:
        return following.configure(database, fish, request.get("enabled"))
    if op == "journal" and not request.keys() - {"op", "day", "offset"}:
        return following.journal(database, fish, request.get("day"), request.get("offset", 0))
    if op == "progress" and request.keys() == {"op"}:
        return following.progress(database, int(now()))
    if op == "preferences" and not request.keys() - {"op", "settings", "schedule"}:
        return following.preferences(database, fish, {k:v for k,v in request.items() if k != "op"})
    account = feed._account(request.get("account"))
    token = request.get("token")
    if "token" in request and (not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{32}", token)):
        raise ValueError("invalid Following round token")
    if op == "claim" and request.keys() - {"requestId", "observedIds"} == {"op", "account", "manual"}:
        observed = request.get("observedIds")
        if "observedIds" in request and (not observed or not feed.valid_post_ids(observed) or not request.get("requestId")):
            raise ValueError("invalid observed checkpoint")
        result = following.claim(database, fish, account, request["manual"], request.get("requestId"), observed)
        if result["status"] == "claimed":
            fish.following_activity = (result["token"], fish.now() + following.READER_IDLE_TIMEOUT)
        return result
    if op == "finish" and request.keys() == {"op", "account", "token", "outcome"}:
        return following.finish(database, account, token, request["outcome"], int(now()))
    if op == "pending" and request.keys() - {"token"} == {"op", "account", "ids"}:
        ids = request["ids"]
        if not feed.valid_post_ids(ids):
            raise ValueError("invalid observed post IDs")
        with diary._storage(database) as db:
            if token:
                following._tables(db)
                db.execute("BEGIN IMMEDIATE")
                _, phase, chosen = following.lease(db, account, token, int(now()))
                if fish is not None:
                    if fish.active is not None:
                        raise FishError("x_fish_busy")
                    fish.following_activity = (token, fish.now() + following.READER_IDLE_TIMEOUT)
                if phase == "selected":
                    if chosen["id"] not in ids:
                        raise FishError("x_selection_missing")
                    return {"status":"ready", "ids":[chosen["id"]]}
                if ids and phase == "new":
                    # The reader has saved this batch. A restart can replay the
                    # deduplication before asking the model to choose from it.
                    db.execute("UPDATE x_following_round SET phase='selecting' WHERE token=?", (token,))
            return {"status":"ready", "ids":diary.pending_ids(db, account, ids, int(now()))}
    if request.get("op") == "diary":
        if request.keys() - {"op", "account", "day", "offset"}:
            raise ValueError("invalid diary request")
        return diary.read_day(database, account, request.get("day"), request.get("offset", 0), now=int(now()))
    if request.get("op") == "select":
        if request.keys() != {"op", "account", "token" if token else "settings", "candidates", "model"}:
            raise ValueError("invalid selection fields")
        candidates = request["candidates"]
        if not isinstance(candidates, list) or len(candidates) > 20:
            raise ValueError("invalid candidate list")
        originals = {}
        for row in candidates:
            if (not isinstance(row, dict) or row.keys() - {"hasVideo"} != {"id", "url", "author", "text"}
                    or type(row.get("hasVideo", False)) is not bool):
                raise ValueError("invalid candidate")
            post_id, author, text, *_ = feed._post(row)
            if len(text) > 1920 or post_id in originals or row["url"] != feed._url(post_id, author):
                raise ValueError("invalid candidate")
            originals[post_id] = dict(id=post_id, author=author, text=text, url=row["url"], hasVideo=row.get("hasVideo", False))
        if token:
            prefs, phase, chosen = following.start_selection(database, account, token, int(now()))
            if phase == "no_match":
                return {"status": phase}
            if phase == "selected":
                if chosen != originals.get(chosen["id"]):
                    raise FishError("x_selection_missing")
                return {"status": phase, "id": chosen["id"]}
        else:
            prefs = settings_value(request["settings"])
        pending = diary.pending_posts(database, account, list(originals.values()), now=int(now()))
        questions = []
        if fish is not None and token and pending and prefs["thoughts"]:
            questions = await asyncio.to_thread(following.b_reading_questions, database, fish, account, token, int(now()))
            if questions and not following.b_round_enabled(database,fish,account,token,int(now())):
                questions = []
        options = {"reading_questions": questions} if questions else {}
        pick = await select(pending, prefs, request["model"], profile=profile, **options)
        if token:
            target = originals[pick["id"]] if pick["status"] == "selected" else None
            ref = pick.pop("question", None)
            chosen = None
            if ref is not None:
                chosen = following.checked_b_question(database,fish,account,token,int(now()),questions[ref])
                if not chosen:
                    target, pick = None, {"status":"no_match"}
            following.end_selection(database, account, token, int(now()), target, chosen)
            return pick
        if pick["status"] == "no_match":
            return {"status": "no_match"}
        target = originals[pick["id"]]
        with diary._storage(database) as db:
            _init(db)
            db.execute("""INSERT INTO x_fish_selection(account,id,material,prefs) VALUES(?,?,?,?)
                ON CONFLICT(account,id) DO UPDATE SET material=excluded.material,prefs=excluded.prefs""",
                (account, target["id"], json.dumps(target), json.dumps(prefs)))
        return {"status": "selected", "id": target["id"]}
    if request.get("op") != "write" or request.keys() - {"token"} != {"op", "account", "id", "frames", "model"}:
        raise ValueError("invalid writing fields")
    post_id = request["id"]
    if not isinstance(post_id, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", post_id):
        raise ValueError("invalid post id")
    frames = _frames(request["frames"])
    if token:
        prefs, material, started_at = following.for_write(database, account, token, post_id, int(now()))
    else:
        with diary._storage(database) as db:
            _init(db)
            row = db.execute("SELECT material,prefs FROM x_fish_selection WHERE account=? AND id=?",
                             (account, post_id)).fetchone()
        if not row:
            raise FishError("x_selection_missing")
        material, prefs = map(json.loads, row)
    # A visual attempt and text-format retries share one bounded management request.
    try:
        options = {}
        if token:
            def verify_round(db):
                return following.verify_write(db, account, token, post_id, int(now()))
            def private_allowed(db=None):
                if db is None:
                    with following.readonly_recall_database(database) as reader:
                        return private_allowed(reader)
                frozen, _ = verify_round(db)
                return (frozen["thoughts"] and following.memory_account(db) == account
                        and following._reading(fish)[1]["thoughts"])
            def write_owner(db):
                verify_round(db)
                return "following:" + diary._revisit_receipt(db, account, token)
            options = {"following": True, "require_video": bool(frames) or material.get("hasVideo", False),
                       "started_at": started_at, "verify_round": verify_round, "round_token": token,
                       "write_owner": write_owner}
            if fish is not None:
                options["private_allowed"] = private_allowed
        if fish is not None and token and prefs["thoughts"]:
            def confirm(db=None):
                return following.checked_b_question(database,fish,account,token,int(now()),db=db)
            if confirm():
                options["confirm_question"] = confirm
                options["revisit_deadline"] = asyncio.get_running_loop().time() + 480
        outcome = await asyncio.wait_for(write(database, account, material, prefs,
                                               request["model"], frames=frames, profile=profile, clock=now, **options), timeout=490)
    except asyncio.TimeoutError:
        raise FishError("model_timeout") from None
    if outcome["status"] == "no_evidence":
        return {"status": "no_evidence", "id": post_id}
    return {"status": outcome["status"], "id": post_id, "source": outcome["entry"]["source"]}
