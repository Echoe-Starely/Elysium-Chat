"""Bilibili account storage and anonymous public-page rendering."""
import asyncio
import ctypes
import hmac
import json
import os
import re
import struct
from pathlib import Path
import importlib.util

_spec = importlib.util.spec_from_file_location("chat_browser_web", Path(__file__).with_name("chat_web.py"))
web = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(web)
SOCKET = "/var/run/elysium-chat/browser/control.sock"
KEY_FILE = "/run/elysium-secrets/website-key"
MAX = 8 * 1024 * 1024
RESERVED = set("home explore search notifications messages settings login logout signup i intent compose tos privacy".split())


class BrowserError(Exception):
    def __init__(self, code, message, status=409):
        self.code, self.message, self.status = code, message, status
        super().__init__(message)


def unavailable():
    return BrowserError("browser_unavailable", "隔离浏览器组件尚未就绪。", 503)


class Client:
    def __init__(self, reader, writer):
        self.reader, self.writer, self.sequence = reader, writer, 0

    @classmethod
    async def open(cls):
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(SOCKET), 3)
            writer.write(b"R")
            await writer.drain()
            return cls(reader, writer)
        except (OSError, AttributeError, asyncio.TimeoutError):
            raise unavailable() from None

    async def request(self, operation):
        self.sequence += 1
        packet = json.dumps({"Operation":{"id":self.sequence,"request":operation}}, ensure_ascii=False).encode()
        if len(packet) > MAX:
            raise BrowserError("browser_request","网页操作内容过大。",422)
        async def call():
            self.writer.write(struct.pack("!I",len(packet)) + packet)
            await self.writer.drain()
            size, = struct.unpack("!I", await self.reader.readexactly(4))
            if size > MAX:
                raise ValueError()
            answer = json.loads(await self.reader.readexactly(size))
            if answer["id"] != self.sequence or not isinstance(answer["result"],dict):
                raise ValueError()
            if "Ok" not in answer["result"]:
                # The browser can report upstream errors; only product-owned fixed text leaves this channel.
                errors = {"website_stale_frame":"登录画面已变化，请获取新画面再操作。",
                          "website_focus":"请先点击 X 登录页自己的输入框。嵌入其他网站的区域无法接收账号密码。",
                          "website_origin":"登录页已离开 X 或网络连接失败，已停止输入。",
                          "website_login":"请在 X 登录并确认身份后保存。"}
                code = answer["result"].get("Err")
                if isinstance(code,str) and code in errors:
                    raise BrowserError(code,errors[code])
                raise BrowserError("browser_action","浏览器未能确认操作。请重新获取画面或检查网站连接。",502)
            return answer["result"]["Ok"]
        try:
            return await asyncio.wait_for(call(),55)
        except (OSError, ValueError, TypeError, KeyError, asyncio.IncompleteReadError, asyncio.TimeoutError):
            self.close()
            raise unavailable() from None

    def close(self):
        self.writer.close()


def secretbox(account, payload, key_file, decode=False):
    """libsodium XSalsa20-Poly1305 with a separate key per QQ account."""
    try:
        master = bytes.fromhex(Path(key_file).read_text(encoding="ascii").strip())
        if len(master) != 32:
            raise ValueError()
        key = hmac.digest(master, b"elysium/chat/x-cookie/v1\0" + account.encode("ascii"), "sha256")
        sodium = ctypes.CDLL("libsodium.so.23")
        if sodium.sodium_init() < 0:
            raise ValueError()
        if decode:
            if not 40 <= len(payload) <= 128*1024:
                raise ValueError()
            nonce, src = payload[:24], payload[24:]
            dest = ctypes.create_string_buffer(len(src)-16)
            fn = sodium.crypto_secretbox_open_easy
        else:
            nonce, src = os.urandom(24), payload
            dest = ctypes.create_string_buffer(len(src)+16)
            fn = sodium.crypto_secretbox_easy
        fn.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulonglong, ctypes.c_void_p, ctypes.c_void_p]
        if fn(dest, src, len(src), nonce, key) != 0:
            raise ValueError()
        return dest.raw if decode else nonce + dest.raw
    except (OSError, AttributeError, ValueError, UnicodeError):
        raise BrowserError("website_secret","网站登录凭据无法安全保存或读取。",503) from None


def page_text(page):
    try:
        final = web.public_url(page["url"])
        html = page["html"]
        if not final or not isinstance(html,str) or len(html)>4*1024*1024:
            raise ValueError()
        if re.search(r"""<title\b[^>]*\bdata-l10n-id=["'](?:neterror|certerror)-|href=["']chrome://global/skin/aboutNetError\.css""",
                     html[:12000], re.I):
            raise BrowserError("web_network","浏览器未能通过设备的网络策略连接目标网站。",502)
        parser = web.PageText()
        parser.feed(html)
        parser.close()
        title = "".join(parser.title).strip()
        body = "\n".join(" ".join(s.split()) for s in "".join(parser.body).splitlines() if s.strip())
        if not body:
            raise ValueError()
        return {"url":final,"title":title[:160],"text":body[:12000]}
    except (TypeError,ValueError,KeyError,AssertionError):
        raise BrowserError("web_content","页面没有返回可核对的公开正文。",422) from None


class Website:
    def __init__(self, db, key_file=KEY_FILE):
        self.db, self.key_file = db, key_file
        self.bili = None
        self.reader_client = None
        self.reading = False
        self.epoch = 0

    async def close(self):
        self.epoch += 1
        if self.reader_client:
            self.reader_client.close()

    def bili_account(self):
        if self.bili is None:
            spec = importlib.util.spec_from_file_location("chat_bili_account", Path(__file__).with_name("chat_bili_account.py"))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            self.bili = module.BiliAccount(self.db, secretbox, self.key_file)
            self.bili_error = module.LoginError
        return self.bili

    async def read_page(self, request):
        if self.reading:
            raise BrowserError("website_busy","隔离浏览器正在使用。")
        self.reading = True
        epoch = self.epoch
        client = None
        try:
            client = await Client.open()
            if self.epoch != epoch:
                raise BrowserError("website_session","网站会话已改变。")
            self.reader_client = client
            reply = await client.request(request)
            return reply.get("Page") if isinstance(reply,dict) else None
        finally:
            if client:
                client.close()
            self.reader_client = None
            self.reading = False

    async def render(self, url):
        url = web.public_url(url)
        if not url:
            raise BrowserError("website_target","请提供公开网页链接。",422)
        return page_text(await self.read_page({"Render":{"url":url}}))
