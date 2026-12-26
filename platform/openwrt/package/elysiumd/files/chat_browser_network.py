"""DNS-pinned public TCP egress for a browser running with Docker network=none."""
import asyncio
import contextlib
import importlib.util
import os
import socket
import stat
import struct
from pathlib import Path

_spec = importlib.util.spec_from_file_location("browser_web",Path(__file__).with_name("chat_web.py"))
web = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(web)
EGRESS = "/var/run/elysium-chat/browser-net/egress.sock"
LIMIT = 24 * 1024 * 1024


def x_resource(host, port):
    return port==443 and any(host==base or host.endswith("."+base) for base in ("x.com","twitter.com","twimg.com"))


def peer_uid(writer):
    return struct.unpack("3i",writer.get_extra_info("socket").getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))[1]


def owned_address(family, addr):
    with socket.socket(family) as local:
        try:
            local.bind((addr,0))
            return True
        except OSError:
            return False


async def public_connect(host,port):
    scheme = "https" if port == 443 else "http"
    if port not in (80,443) or web.public_url(scheme+"://"+host+"/") != scheme+"://"+host+"/":
        raise ValueError()
    loop = asyncio.get_running_loop()
    entries = await loop.getaddrinfo(host+".",port,type=socket.SOCK_STREAM,proto=socket.IPPROTO_TCP)
    if not entries or any(not web.public_address(e[4][0]) or owned_address(e[0],e[4][0]) for e in entries):
        raise ValueError()
    for family, typ, proto, _, address in entries[:6]:
        sock = socket.socket(family,typ,proto)
        sock.setblocking(False)
        try:
            await asyncio.wait_for(loop.sock_connect(sock,address),3)
            return await asyncio.open_connection(sock=sock)
        except BaseException as error:
            sock.close()
            if not isinstance(error,(TimeoutError,OSError)):
                raise
    raise ConnectionError()


async def exchange(a,b,c,d,cap=LIMIT):
    async def pump(reader, writer):
        sent = 0
        while sent < cap:
            data = await asyncio.wait_for(reader.read(min(65536,cap-sent)),30)
            if not data:
                return
            sent += len(data)
            writer.write(data)
            await writer.drain()
    tasks = [asyncio.create_task(pump(a,d)),asyncio.create_task(pump(c,b))]
    try:
        await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED,timeout=75)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)


async def proxy(reader,writer,slots):
    remote = None
    try:
        if peer_uid(writer) != 10003 or slots.locked():
            return
        async with slots:
            async def negotiate():
                scope = await reader.readexactly(1)
                if scope not in (b"X",b"P"):
                    raise ValueError()
                version, count = await reader.readexactly(2)
                if version != 5 or not 1<=count<=8 or 0 not in await reader.readexactly(count):
                    raise ValueError()
                writer.write(b"\x05\x00")
                await writer.drain()
                if await reader.readexactly(4) != b"\x05\x01\x00\x03":
                    raise ValueError()
                size = (await reader.readexactly(1))[0]
                host = (await reader.readexactly(size)).decode("ascii").lower()
                port, = struct.unpack("!H",await reader.readexactly(2))
                if scope==b"X" and not x_resource(host,port):
                    raise ValueError()
                return await public_connect(host,port)
            upstream, remote = await asyncio.wait_for(negotiate(),12)
            writer.write(b"\x05\x00\x00\x01"+bytes(6))
            await writer.drain()
            await exchange(reader,writer,upstream,remote)
    except (OSError,ValueError,asyncio.IncompleteReadError,asyncio.TimeoutError):
        with contextlib.suppress(OSError):
            writer.write(b"\x05\x02\x00\x01"+bytes(6))
    finally:
        if remote:
            remote.close()
        writer.close()


async def serve():
    # The OS provides a separate private directory. Legacy launchers without it
    # continue to serve QQ while browser operations report component unavailable.
    directory = Path(EGRESS).parent
    if not directory.is_dir():
        return
    if os.path.lexists(EGRESS):
        if not stat.S_ISSOCK(os.lstat(EGRESS).st_mode):
            return
        os.unlink(EGRESS)
    slots = asyncio.Semaphore(32)
    server = await asyncio.start_unix_server(lambda r,w:proxy(r,w,slots),EGRESS,limit=65536)
    os.chmod(EGRESS,0o660)
    async with server:
        await server.serve_forever()
