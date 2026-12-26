"""Bilibili login and scoped site actions for the currently connected QQ account."""
import asyncio
import contextlib
import json
import os
import re
import secrets
import signal
import subprocess
import time
from urllib.parse import urlencode, urlsplit


PASSPORT = "passport.bilibili.com"
GENERATE = "/x/passport-login/web/qrcode/generate"
POLL = "/x/passport-login/web/qrcode/poll"
IDENTITY = "/x/web-interface/nav"
READER = "/usr/lib/elysium-chat/bili-reader"
INTERVAL = 2
TTL = 180


class LoginError(Exception):
    def __init__(self, code, message, status=409):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


FISH_ERRORS = {
    "bili_request": ("视频链接或发布内容无效。", 422),
    "bili_auth": ("哔哩哔哩登录已失效或账号已变化，请重新扫码。", 401),
    "bili_csrf": ("已有登录仅能读取。请重新扫描二维码以启用评论和分享。", 403),
    "bili_limited": ("哔哩哔哩要求验证或暂时限流，请稍后到客户端查看。", 429),
    "bili_unavailable": ("暂时无法从哔哩哔哩读取视频或账号信息。", 502),
    "bili_owner": ("无法核对要提及的哔哩哔哩主号 UID。", 422),
    "bili_rejected": ("哔哩哔哩未接受这次发布。", 409),
    "bili_uncertain": ("尚未取得发布回执，请先在哔哩哔哩核对，避免重复发布。", 502),
}


def fish_error(code):
    message, status = FISH_ERRORS[code]
    return LoginError(code, message, status)


async def fish_request(request):
    writing = request["op"] in ("comment", "share")
    try:
        child = await asyncio.create_subprocess_exec(READER, "--fish", stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, start_new_session=True)
    except OSError:
        raise fish_error("bili_unavailable") from None
    completed = False
    async def exchange():
        child.stdin.write(json.dumps(request,ensure_ascii=False).encode("utf-8"))
        await child.stdin.drain()
        child.stdin.close()
        chunks = bytearray()
        while block := await child.stdout.read(16384):
            chunks.extend(block)
            if len(chunks) > 128 * 1024:
                raise ValueError("response too large")
        if await child.wait():
            raise ValueError("site helper failed")
        return json.loads(chunks)
    try:
        response = await asyncio.wait_for(exchange(),timeout=36)
        completed = True
        if not isinstance(response, dict):
            raise ValueError("invalid response")
        code = response.get("error")
        if isinstance(code, str) and code in FISH_ERRORS:
            raise fish_error(code)
        data = response["data"]
        if not isinstance(data, dict if writing else list):
            raise ValueError("invalid result")
        return data
    except (OSError, ValueError, KeyError, asyncio.TimeoutError):
        raise fish_error("bili_uncertain" if writing else "bili_unavailable") from None
    finally:
        if not completed:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(child.pid, signal.SIGKILL)
            await child.wait()


def request(host, path, cookie=""):
    # The native reader applies the same HTTPS and World DNS routing as video reads.
    poll_prefix = POLL + "?qrcode_key="
    try:
        if (host, path) == (PASSPORT, GENERATE) and not cookie:
            operation, secret = "--qr-create", ""
        elif host == PASSPORT and path.startswith(poll_prefix) and not cookie:
            operation, secret = "--qr-poll", path[len(poll_prefix):]
        elif (host, path) == ("api.bilibili.com", IDENTITY) and cookie:
            operation, secret = "--qr-identity", cookie
        else:
            raise ValueError()
        result = subprocess.run([READER, operation], input=secret.encode("ascii"), stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=12, check=True)
        payload = json.loads(result.stdout)
        if not isinstance(payload.get("data"), dict) or not isinstance(payload.get("cookie"), str):
            raise ValueError()
        return payload["data"], payload["cookie"]
    except (OSError, ValueError, subprocess.SubprocessError):
        raise LoginError("bili_network", "无法从哔哩哔哩取得登录状态，请稍后重试。", 502) from None


def valid_qr(url):
    if not isinstance(url, str) or len(url) > 2048 or not url.isascii() or any(ord(c) <= 32 or ord(c) == 127 for c in url):
        return False
    try:
        dest = urlsplit(url)
        return (dest.scheme == "https" and (dest.netloc, dest.path) in (
                (PASSPORT, "/h5-app/passport/login/scan"),
                ("account.bilibili.com", "/h5-app/passport/login/scan"),
                ("account.bilibili.com", "/h5/account-h5/auth/scan-web")) and bool(dest.query)
                and not dest.fragment and "\\" not in url)
    except ValueError:
        return False


class BiliAccount:
    def __init__(self, db, crypt, key_file, fetch=None):
        self.db, self.crypt, self.key_file = db, crypt, key_file
        self.fetch = fetch or self.fetch_remote
        self.challenge = None
        self.epoch = 0
        self.next_start = 0
        self.gate = asyncio.Lock()
        db.execute("CREATE TABLE IF NOT EXISTS chat_bilibili(account TEXT PRIMARY KEY, uid TEXT NOT NULL, username TEXT NOT NULL, session BLOB NOT NULL)")

    @staticmethod
    async def fetch_remote(host, path, cookie=""):
        return await asyncio.to_thread(request, host, path, cookie)

    def status(self, account):
        row = self.db.execute("SELECT uid,username FROM chat_bilibili WHERE account=?", (account,)).fetchone()
        return {"connected": True, "uid": row[0], "username": row[1]} if row else {"connected": False}

    def cookie(self, account):
        row = self.db.execute("SELECT session FROM chat_bilibili WHERE account=?", (account,)).fetchone()
        if not row:
            return ""
        return self.crypt("bilibili/" + account, row[0], self.key_file, decode=True).decode("ascii")

    async def discover(self, account):
        return await fish_request({"op":"discover","cookie":self.cookie(account)})

    async def publish(self, account, op, url, text, owner_uid=""):
        info = self.status(account)
        if not info["connected"]:
            raise fish_error("bili_auth")
        if op not in ("comment", "share") or (op == "comment" and owner_uid):
            raise fish_error("bili_request")
        request = {"op":op, "uid":info["uid"], "url":url, "text":text, "cookie":self.cookie(account)}
        if op == "share":
            request["owner_uid"] = owner_uid or ""
        return await fish_request(request)

    def close(self):
        self.challenge = None
        self.epoch += 1

    async def action(self, account, data, still_current):
        op = data["op"]
        if op == "status":
            return self.status(account)
        # A logout/cancel during remote verification immediately invalidates the pending save.
        if op == "logout":
            self.close()
            with self.db:
                self.db.execute("DELETE FROM chat_bilibili WHERE account=?", (account,))
            return self.status(account)
        if op == "cancel":
            if self.challenge and self.challenge["account"] == account and self.challenge["id"] == data.get("sessionId"):
                self.challenge = None
            return self.status(account)
        async with self.gate:
            if op == "verify":
                cookie, epoch = self.cookie(account), self.epoch
                if not cookie:
                    return self.status(account)
                identity, _ = await self.fetch("api.bilibili.com", IDENTITY, cookie)
                if not await still_current() or self.epoch != epoch:
                    raise LoginError("bili_session", "账号已改变，请重新打开账号登录。")
                if identity.get("isLogin") is not True or str(identity.get("mid")) != self.status(account)["uid"]:
                    self.close()
                    with self.db:
                        self.db.execute("DELETE FROM chat_bilibili WHERE account=?", (account,))
                    return {"connected": False, "phase": "revoked"}
                return self.status(account)
            if op == "start":
                now = time.monotonic()
                if now < self.next_start:
                    raise LoginError("bili_wait", "请稍等两秒再刷新二维码。", 429)
                self.next_start = now + INTERVAL
                challenge = self.challenge = {"account": account, "id": secrets.token_hex(16), "expires": now + TTL,
                                              "next": now + INTERVAL, "phase": "waiting"}
                record, _ = await self.fetch(PASSPORT, GENERATE)
                key = record.get("qrcode_key")
                if not valid_qr(record.get("url")) or not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,256}", key):
                    raise LoginError("bili_qr", "哔哩哔哩返回的二维码无效，请刷新。", 502)
                challenge.update(key=key, qrUrl=record["url"])
            elif op == "poll":
                challenge = self.challenge
                if not challenge or challenge["account"] != account or challenge["id"] != data.get("sessionId"):
                    raise LoginError("bili_session", "当前登录已结束，请重新获取二维码。")
                now = time.monotonic()
                if now >= challenge["expires"]:
                    self.challenge = None
                    return {**self.status(account), "phase": "expired"}
                if now >= challenge["next"]:
                    challenge["next"] = now + INTERVAL
                    result, cookie = await self.fetch(PASSPORT, POLL + "?" + urlencode({"qrcode_key": challenge["key"]}))
                    if self.challenge is not challenge:
                        raise LoginError("bili_session", "当前登录已结束，请重新获取二维码。")
                    code = result.get("code")
                    if code == 86038:
                        self.challenge = None
                        return {**self.status(account), "phase": "expired"}
                    if code == 0:
                        if not cookie:
                            raise LoginError("bili_identity", "没有收到可验证的登录凭据，请重新扫码。")
                        identity, _ = await self.fetch("api.bilibili.com", IDENTITY, cookie)
                        uid, name = str(identity.get("mid", "")), identity.get("uname")
                        if (identity.get("isLogin") is not True or not re.fullmatch(r"[1-9][0-9]{0,19}", uid)
                                or not isinstance(name, str) or not name or len(name.encode()) > 128
                                or any(ord(c) < 32 or ord(c) == 127 for c in name)
                                or any(value.partition("=")[2] in name for value in cookie.split("; ") if value.partition("=")[2])):
                            raise LoginError("bili_identity", "无法核实哔哩哔哩账号，请重新扫码。")
                        if not await still_current() or self.challenge is not challenge or time.monotonic() >= challenge["expires"]:
                            raise LoginError("bili_session", "当前登录已结束，请重新获取二维码。")
                        blob = self.crypt("bilibili/" + account, cookie.encode("ascii"), self.key_file)
                        with self.db:
                            self.db.execute("INSERT OR REPLACE INTO chat_bilibili VALUES(?,?,?,?)", (account, uid, name, blob))
                        self.close()
                        return self.status(account)
                    if code not in (86090, 86101):
                        raise LoginError("bili_session", "哔哩哔哩登录未完成，请重新扫码。")
                    challenge["phase"] = "scanned" if code == 86090 else "waiting"
            else:
                raise LoginError("bili_op", "不支持此登录操作。", 422)
            if self.challenge is not challenge:
                raise LoginError("bili_session", "当前登录已结束，请重新获取二维码。")
            return {**self.status(account), "sessionId": challenge["id"], "phase": challenge["phase"], "qrUrl": challenge["qrUrl"]}
