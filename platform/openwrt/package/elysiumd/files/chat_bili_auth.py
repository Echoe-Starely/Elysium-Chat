"""Direct Bilibili Passport QR login. The service serializes calls to this class."""
from __future__ import annotations

import http.client
import json
import re
import secrets
import socket
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlsplit

PASSPORT = "passport.bilibili.com"
API = "api.bilibili.com"
QR_TTL = 180
POLL_INTERVAL = 2
MAX_BODY = 128 * 1024
FEED_PATH = "/x/polymer/web-dynamic/v1/feed/all?type=video&page=1"
MAX_FEED_BODY = 2 * 1024 * 1024
MAX_FEED_ITEMS = 20
HTTP_TIMEOUT = 8
BV_ID = re.compile(r"BV[A-Za-z0-9]{10}")
COOKIE_NAMES = ("SESSDATA", "bili_jct", "buvid3")
UID = re.compile(r"[1-9][0-9]{0,19}")
QR_KEY = re.compile(r"[A-Za-z0-9_-]{1,256}")
COOKIE_VALUE = re.compile(r"[\x21\x23-\x2b\x2d-\x3a\x3c-\x5b\x5d-\x7e]{1,8192}")


class BiliAuthError(Exception):
    def __init__(self, code, *, verified_uid=None):
        super().__init__(code)
        self.code = code
        self.verified_uid = verified_uid


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: tuple[tuple[str, str], ...] = field(repr=False)
    body: bytes = field(repr=False)


def _default_fetch(host, path, headers):
    # HTTPSConnection uses system trust, does not follow redirects or use proxy env.
    connection = http.client.HTTPSConnection(host, timeout=HTTP_TIMEOUT)
    deadline = time.monotonic() + HTTP_TIMEOUT
    timer = None
    try:
        connection.connect()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError()
        transport = connection.sock

        def stop_reading():
            # A socket inactivity timeout alone can be renewed by every received byte.
            try:
                transport.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        timer = threading.Timer(remaining, stop_reading)
        timer.daemon = True
        timer.start()
        connection.request("GET", path, headers=headers)
        with connection.getresponse() as response:
            limit = MAX_BODY if host == PASSPORT or path == "/x/web-interface/nav" else MAX_FEED_BODY
            body = response.read(limit + 1)
            if time.monotonic() >= deadline:
                raise TimeoutError()
            return HttpResponse(response.status, tuple(response.getheaders()), body)
    except (OSError, http.client.HTTPException) as error:
        raise BiliAuthError("bili_network") from error
    finally:
        if timer is not None:
            timer.cancel()
        connection.close()


def _qr_url(raw, key):
    if (not isinstance(raw, str) or len(raw) > 2048 or not raw.isascii()
            or re.search(r"[\x00-\x20\x7f\\]", raw) or not isinstance(key, str) or not QR_KEY.fullmatch(key)):
        raise BiliAuthError("bili_qr_invalid")
    url = urlsplit(raw)
    query = parse_qs(url.query, keep_blank_values=True)
    tickets = query.get("qrcode_key", []) + query.get("oauthKey", [])
    if (url.scheme != "https" or url.netloc not in (PASSPORT, "account.bilibili.com")
            or not url.path.startswith("/") or url.fragment
            or tickets != [key]):
        raise BiliAuthError("bili_qr_invalid")
    return raw


def _credentials(values):
    cookies = {}
    for name in COOKIE_NAMES:
        if name in values:
            value = values[name]
            if not isinstance(value, str) or not COOKIE_VALUE.fullmatch(value):
                raise BiliAuthError("bili_cookie_invalid")
            cookies[name] = value
    if (len(cookies.get("SESSDATA", "")) < 20
            or not re.fullmatch(r"[0-9a-fA-F]{32}", cookies.get("bili_jct", ""))):
        raise BiliAuthError("bili_cookie_invalid")
    return cookies


def _response_cookies(headers):
    values = {}
    for name, line in headers:
        if name.lower() != "set-cookie":
            continue
        key, sep, value = line.split(";", 1)[0].partition("=")
        if sep and key.strip() in COOKIE_NAMES:
            key, value = key.strip(), value.strip()
            if key in values and values[key] != value:
                raise BiliAuthError("bili_cookie_conflict")
            values[key] = value
    return _credentials(values)


def _video_card(row):
    if not isinstance(row, dict):
        raise BiliAuthError("bili_feed_invalid")
    if row.get("type") != "DYNAMIC_TYPE_AV":
        return None
    try:
        major = row["modules"]["module_dynamic"]["major"]
        if major.get("type") in ("MAJOR_TYPE_NONE", "MAJOR_TYPE_BLOCKED"):
            return None
        archive = major["archive"]
        bvid, title, author = archive["bvid"], archive["title"], row["modules"]["module_author"]["name"]
    except (AttributeError, KeyError, TypeError):
        raise BiliAuthError("bili_feed_invalid") from None
    if not isinstance(bvid, str) or not BV_ID.fullmatch(bvid) or not isinstance(title, str) or not isinstance(author, str):
        raise BiliAuthError("bili_feed_invalid")
    return {"bvid": bvid, "title": _label(title, 240), "author": _label(author, 80),
            "url": f"https://www.bilibili.com/video/{bvid}/"}


def _video_cards(data):
    rows = data.get("items")
    if not isinstance(rows, list):
        raise BiliAuthError("bili_feed_invalid")
    cards = {}
    malformed = False
    for row in rows:
        try:
            card = _video_card(row)
        except BiliAuthError:
            malformed = True
            continue
        if card is not None:
            cards.setdefault(card["bvid"], card)
            if len(cards) == MAX_FEED_ITEMS:
                break
    if malformed and not cards:
        raise BiliAuthError("bili_feed_invalid")
    return list(cards.values())


def _label(value, limit):
    text = " ".join(value.split())[:limit].strip()
    if not text or any(ord(char) < 32 or 0x7f <= ord(char) <= 0x9f
                       or 0xd800 <= ord(char) <= 0xdfff for char in text):
        raise BiliAuthError("bili_feed_invalid")
    return text


@dataclass
class Challenge:
    url: str = field(repr=False)
    key: str = field(repr=False)
    expires_at: int
    deadline: float
    next_poll: float
    id: str = field(default_factory=lambda: secrets.token_hex(16))
    status: str = "waiting"
    cookies: dict | None = field(default=None, repr=False)

    def view(self):
        return {"status": self.status, "expiresAt": self.expires_at, "qrUrl": self.url,
                "challengeId": self.id}


class BiliQrAuth:
    def __init__(self, load_credentials, save_credentials, *, fetch=_default_fetch,
                 now=time.time, monotonic=time.monotonic):
        from chat_bili_discovery import InterestSearch

        self.load_credentials = load_credentials
        self.save_credentials = save_credentials
        self.fetch = fetch
        self.now = now
        self.monotonic = monotonic
        self.challenge = None
        self.next_start = 0
        self._interest_search = InterestSearch()
        self.state = {"status": "idle"}

    def _request(self, host, path, cookies=None, *, signed_out_ok=False):
        headers = {"User-Agent": "Mozilla/5.0", "Referer": "https://passport.bilibili.com/login"}
        if cookies:
            headers["Cookie"] = "; ".join(f"{name}={value}" for name, value in cookies.items())
        response = self.fetch(host, path, headers)
        if response.status != 200:
            raise BiliAuthError("bili_network")
        limit = MAX_FEED_BODY if host == API and path == FEED_PATH else MAX_BODY
        if len(response.body) > limit:
            raise BiliAuthError("bili_response_invalid")
        try:
            body = json.loads(response.body)
        except (UnicodeError, ValueError, RecursionError) as error:
            raise BiliAuthError("bili_response_invalid") from error
        if not isinstance(body, dict) or type(body.get("code")) is not int:
            raise BiliAuthError("bili_response_invalid")
        if signed_out_ok and body["code"] == -101:
            return None, response.headers
        if body["code"] != 0 or not isinstance(body.get("data"), dict):
            raise BiliAuthError("bili_response_invalid")
        return body["data"], response.headers

    def _identity(self, cookies):
        data, _ = self._request(API, "/x/web-interface/nav", cookies, signed_out_ok=True)
        if data is None or data.get("isLogin") is False:
            return None
        mid = data.get("mid")
        if data.get("isLogin") is not True or type(mid) not in (int, str) or not UID.fullmatch(str(mid)):
            raise BiliAuthError("bili_identity_invalid")
        return str(mid), data.get("wbi_img")

    def _verified_session(self):
        saved = self.load_credentials()
        if saved is None:
            return None
        if not isinstance(saved, dict) or not UID.fullmatch(str(saved.get("uid", ""))):
            raise BiliAuthError("bili_identity_invalid")
        cookies = _credentials(saved)
        identity = self._identity(cookies)
        if identity is None:
            return None
        uid, images = identity
        if uid != saved["uid"]:
            raise BiliAuthError("bili_uid_mismatch")
        return uid, cookies, images

    def restore(self):
        session = self._verified_session()
        return self._finish("authorized", uid=session[0]) if session else self._finish("idle")

    def read(self):
        return self.discover([], "")

    def discover(self, interests, request_id, page=1):
        from chat_bili_material import MaterialError

        session = self._verified_session()
        if session is None:
            return self._finish("idle")
        uid, cookies, images = session
        try:
            following_error = None
            try:
                data, _ = self._request(API, FEED_PATH, cookies, signed_out_ok=True)
                if data is None:
                    return self._finish("idle")
                following = _video_cards(data)
            except BiliAuthError as error:
                if not interests:
                    raise
                following = []
                following_error = error.code
            if interests:
                following = self._interest_search.candidates(
                    following, uid=uid, interests=interests, request_id=request_id, cookies=cookies,
                    images=images, fetch=self.fetch, now=self.now, monotonic=self.monotonic,
                    following_error=following_error, page=page)
            return {"status": "read", "uid": uid, "items": following}
        except (BiliAuthError, MaterialError) as error:
            if error.code == "bili_signed_out":
                return self._finish("idle")
            raise BiliAuthError(error.code, verified_uid=uid) from error

    def material(self, bvid, page, *, include_details=False):
        from chat_bili_material import MaterialError, read_material

        session = self._verified_session()
        if session is None:
            return self._finish("idle")
        uid, cookies, images = session
        try:
            result = read_material(bvid, page, cookies=cookies, fetch=self.fetch,
                                   wbi_images=images, now=self.now, include_details=include_details)
        except (MaterialError, BiliAuthError) as error:
            if error.code == "bili_signed_out":
                return self._finish("idle")
            raise BiliAuthError(error.code, verified_uid=uid) from error
        return {"status": "material", "uid": uid, **result}

    def frames(self, bvid, page, cid, expected_uid):
        from chat_bili_frames import read_frames
        from chat_bili_material import MaterialError

        session = self._verified_session()
        if session is None:
            return self._finish("idle")
        uid, cookies, images = session
        if uid != expected_uid:
            raise BiliAuthError("bili_uid_mismatch")
        try:
            result = read_frames(bvid, page, cid, cookies=cookies, fetch=self.fetch,
                                 wbi_images=images, now=self.now)
        except (MaterialError, BiliAuthError) as error:
            if error.code == "bili_signed_out":
                return self._finish("idle")
            raise BiliAuthError(error.code, verified_uid=uid) from error
        # A slow download or decode can outlive the authorization used to start it.
        confirmed = self._verified_session()
        if confirmed is None:
            return self._finish("idle")
        if confirmed[0] != uid:
            raise BiliAuthError("bili_uid_mismatch")
        return {"status": "frames", "uid": uid, **result}

    def start(self):
        before = self.monotonic()
        if self.challenge and before < self.challenge.deadline:
            return self.challenge.view()
        if before < self.next_start:
            raise BiliAuthError("bili_login_busy")
        self.challenge = None
        self.next_start = before + POLL_INTERVAL
        expires_at = int(self.now()) + QR_TTL
        data, _ = self._request(PASSPORT, "/x/passport-login/web/qrcode/generate")
        key = data.get("qrcode_key")
        try:
            url = _qr_url(data.get("url"), key)
        except ValueError as error:
            raise BiliAuthError("bili_qr_invalid") from error
        self.challenge = Challenge(url, key, expires_at, before + QR_TTL,
                                   self.monotonic() + POLL_INTERVAL)
        return self.challenge.view()

    def _finish(self, status, **fields):
        self.challenge = None
        self.state = {"status": status, **fields}
        return dict(self.state)

    def poll(self):
        challenge = self.challenge
        if challenge is None:
            return dict(self.state)
        now = self.monotonic()
        if now >= challenge.deadline:
            return self._finish("expired")
        if now < challenge.next_poll:
            return challenge.view()
        challenge.next_poll = now + POLL_INTERVAL
        try:
            if challenge.cookies is None:
                path = "/x/passport-login/web/qrcode/poll?qrcode_key=" + challenge.key
                data, headers = self._request(PASSPORT, path)
                code = data.get("code")
                if type(code) is not int:
                    raise BiliAuthError("bili_response_invalid")
                if code in (86101, 86090):
                    challenge.status = "waiting" if code == 86101 else "scanned"
                    return challenge.view()
                if code == 86038:
                    return self._finish("expired")
                if code != 0:
                    raise BiliAuthError("bili_response_invalid")
                challenge.cookies = _response_cookies(headers)
                challenge.status = "scanned"
            identity = self._identity(challenge.cookies)
            if identity is None:
                raise BiliAuthError("bili_identity_invalid")
            uid, _ = identity
            previous = self.load_credentials()
            if previous is not None and previous.get("uid") != uid:
                raise BiliAuthError("bili_uid_mismatch")
            if self.monotonic() >= challenge.deadline:
                return self._finish("expired")
            self.save_credentials({**challenge.cookies, "uid": uid})
        except BiliAuthError as error:
            if error.code == "bili_network":
                return challenge.view()
            return self._finish("error", error=error.code)
        return self._finish("authorized", uid=uid)

    def cancel(self, challenge_id):
        if self.challenge is not None:
            if self.challenge.id != challenge_id:
                return self.challenge.view()
            return self._finish("cancelled")
        return dict(self.state)
