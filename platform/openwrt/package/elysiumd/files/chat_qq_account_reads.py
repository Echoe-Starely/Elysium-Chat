"""Read-only device account materials for an authorized QQ conversation."""
import asyncio
import base64
import json
import re
import socket
import struct
from functools import partial
from urllib.parse import urlsplit


# The QQ worker has a separate mount namespace but uses the device network
# namespace. Both ends check the kernel's peer identity on this local socket.
ADDRESS = b"\0elysium.chat.qq-account-read.v1"
QQ_UID = 10001
SERVICE_UID = 10005
LIMIT = 700 * 1024
VIDEO = re.compile(r"/video/(BV[A-Za-z0-9]{10})/?")


def peer_uid(writer):
    raw = writer.get_extra_info("socket").getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    return struct.unpack("3i", raw)[1]


async def request(address, uid, command):
    async def exchange():
        reader, writer = await asyncio.open_unix_connection(address, limit=LIMIT)
        try:
            if peer_uid(writer) != uid:
                return {"status": "unavailable"}
            writer.write(json.dumps(command, separators=(",", ":")).encode() + b"\n")
            await writer.drain()
            line = await reader.readline()
            if line.endswith(b"\n") and len(line) <= LIMIT:
                result = json.loads(line)
                if isinstance(result, dict):
                    return result
        finally:
            writer.close()
            await writer.wait_closed()
        return {"status": "unavailable"}

    try:
        return await asyncio.wait_for(exchange(), 100)
    except (OSError, asyncio.TimeoutError, ValueError, RecursionError):
        return {"status": "unavailable"}


async def read_for_qq(data):
    return await request(ADDRESS, SERVICE_UID, data)


class AccountGuard:
    def __init__(self, platform, account, qq_current):
        self.platform, self.account, self.qq_current = platform, account, qq_current

    def __call__(self):
        return self.qq_current()

    async def validate(self):
        if not self():
            return False
        result = await read_for_qq({"op": "identity", "platform": self.platform})
        return self() and result.get("status") == "ready" and result.get("account") == self.account


async def still_current(guard):
    if isinstance(guard, AccountGuard):
        return await guard.validate()
    return guard()


async def read_bili(daemon, url, frames):
    # Production already ships this URL normalizer and public short-link reader.
    import chat_bili as bili
    normalized = bili.target(url)
    if not normalized or type(frames) is not bool:
        return {"status": "unavailable"}
    uid = daemon.account_uid()
    if not uid:
        return {"status": "signed_out"}
    if urlsplit(normalized).hostname == "b23.tv":
        metadata, _ = await bili.read(normalized)
        normalized = bili.target(metadata.get("url"))
    if not normalized or urlsplit(normalized).netloc != "www.bilibili.com":
        return {"status": "unavailable"}
    parsed = urlsplit(normalized)
    match = VIDEO.fullmatch(parsed.path)
    page = int(parsed.query.removeprefix("p=") or 1)
    if not match or page > 1000:
        return {"status": "unavailable"}
    bvid = match[1]
    material = await daemon._shared_read(("qq-material", uid, bvid, page),
        partial(daemon.auth.material, include_details=True), bvid, page)
    if material.get("status") != "material" or material.get("uid") != uid:
        return {"status": "unavailable"}
    record = {"source":"哔哩哔哩", "url":material["url"], "title":material["title"],
              "page":page, "timedSubtitles":[[bili.stamp(cue["at"]), cue["text"]] for cue in material["cues"]],
              "warnings":[]}
    for key in ("author", "description", "part"):
        if material.get(key):
            record[key] = material[key]
    images = []
    if frames and page == 1:
        batch = await daemon.fish_frames(bvid, page, material["cid"])
        if batch.get("status") == "frames" and batch.get("uid") == uid and batch.get("cid") == material["cid"]:
            for frame in batch["frames"][:3]:
                encoded = base64.b64encode(frame["jpeg"]).decode("ascii")
                images.extend([{"type":"text","text":"实际视频画面 " + bili.stamp(frame["at"])},
                               {"type":"image_url","image_url":{"url":"data:image/jpeg;base64," + encoded}}])
    if images:
        record["frameSource"] = "stream"
    elif frames:
        record["warnings"].append("本次没有取得实际视频画面。")
    if daemon.account_uid() != uid:
        return {"status":"unavailable"}
    return {"status":"ready","account":uid,"record":record,"images":images}


async def operate(daemon, data):
    if not isinstance(data, dict):
        return {"status":"unavailable"}
    op, platform = data.get("op"), data.get("platform")
    if op == "identity" and platform == "bili" and data.keys() == {"op", "platform"}:
        uid = daemon.account_uid()
        return {"status":"ready","account":uid} if uid else {"status":"signed_out"}
    if op == "video" and platform == "bili" and data.keys() == {"op", "platform", "url", "frames"}:
        return await read_bili(daemon, data["url"], data["frames"])
    return {"status":"unavailable"}


async def serve_peer(daemon, reader, writer):
    from chat_bili_fish_model import FishError
    try:
        if peer_uid(writer) != QQ_UID:
            return
        try:
            async with asyncio.timeout(95):
                line = await asyncio.wait_for(reader.readline(), 3)
                if not line.endswith(b"\n") or len(line) > 3072:
                    return
                reply = await operate(daemon, json.loads(line))
                raw = json.dumps(reply, ensure_ascii=False, separators=(",",":")).encode()
                if len(raw) > LIMIT-1:
                    raise ValueError("oversized reply")
        except (FishError, OSError, TimeoutError, ValueError, KeyError, TypeError, RecursionError):
            raw = b'{"status":"unavailable"}'
        writer.write(raw + b"\n")
        await writer.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass


async def listen(daemon):
    delay = 2
    while True:
        try:
            server = await asyncio.start_unix_server(partial(serve_peer, daemon), ADDRESS, limit=3072)
            async with server:
                await server.serve_forever()
        except OSError:
            # A QQ read failure must not stop the B scheduler or account restoration.
            await asyncio.sleep(delay)
            delay = min(60, delay * 2)
