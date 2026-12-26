"""Supervise a single Firefox browser lease inside an unprivileged, offline namespace."""
import asyncio
import contextlib
import importlib.util
import os
import signal
import socket
import stat
import struct
import sys
import tempfile
import time
from pathlib import Path

spec = importlib.util.spec_from_file_location("chat_browser_network",Path(__file__).with_name("chat_browser_network.py"))
net = importlib.util.module_from_spec(spec)
spec.loader.exec_module(net)
CONTROL = "/run/elysium-browser/control.sock"
EGRESS = "/run/elysium-browser-net/egress.sock"
BINARY = "/usr/lib/elysium-browser/worker"


async def relay(reader,writer,scope):
    remote = None
    try:
        upstream, remote = await asyncio.wait_for(asyncio.open_unix_connection(EGRESS),3)
        remote.write(scope)
        await remote.drain()
        await net.exchange(reader,writer,upstream,remote)
    except (OSError,asyncio.TimeoutError):
        pass
    finally:
        if remote:
            remote.close()
        writer.close()


async def supervise():
    if os.geteuid() != 10003:
        raise RuntimeError("Browser requires its dedicated OS identity")
    os.umask(0o077)
    if os.path.lexists(CONTROL):
        if not stat.S_ISSOCK(os.lstat(CONTROL).st_mode):
            raise RuntimeError("Unexpected browser control path")
        os.unlink(CONTROL)
    listener = socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
    try:
        listener.bind(CONTROL)
        os.chmod(CONTROL,0o660)
        listener.listen(4)
        listener.setblocking(False)
        loop = asyncio.get_running_loop()
        task = asyncio.current_task()
        loop.add_signal_handler(signal.SIGTERM,task.cancel)
        public = await asyncio.start_server(lambda r,w:relay(r,w,b"P"),"127.0.0.1",0)
        website = await asyncio.start_server(lambda r,w:relay(r,w,b"X"),"127.0.0.1",0)
        async with public,website:
            while True:
                peer,_ = await loop.sock_accept(listener)
                with peer:
                    uid = struct.unpack("3i",peer.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))[1]
                    if uid != 10001:
                        continue
                    try:
                        kind=await asyncio.wait_for(loop.sock_recv(peer,1),3)
                    except asyncio.TimeoutError:
                        continue
                    if kind not in (b"M",b"X",b"R"):
                        continue
                    with tempfile.TemporaryDirectory(prefix="chat-browser-") as temp:
                        port = (public if kind==b"R" else website).sockets[0].getsockname()[1]
                        env = {"LANG":"C.UTF-8","PATH":"/usr/bin:/bin","HOME":temp,"TMPDIR":temp,
                               "HTTPS_PROXY":"socks5h://127.0.0.1:%d"%port}
                        args = ([sys.executable,"-IB",str(Path(__file__).with_name("chat_browser_login.py"))]
                                if kind==b"M" else [BINARY,"--browser-worker"])
                        pid = os.posix_spawn(args[0],args,env,setsid=True,
                                             file_actions=[(os.POSIX_SPAWN_DUP2,peer.fileno(),3)])
                        # The browser protocol owns this socket until EOF or shutdown.
                        peer.close()
                        try:
                            until = time.monotonic()+1850
                            while time.monotonic()<until:
                                if os.waitpid(pid,os.WNOHANG)[0]:
                                    pid = 0
                                    break
                                await asyncio.sleep(.1)
                        finally:
                            if pid:
                                with contextlib.suppress(ProcessLookupError):
                                    os.killpg(pid,signal.SIGKILL)
                                with contextlib.suppress(ChildProcessError):
                                    os.waitpid(pid,0)
    finally:
        listener.close()
        with contextlib.suppress(FileNotFoundError):
            os.unlink(CONTROL)


if __name__ == "__main__":
    with contextlib.suppress(asyncio.CancelledError):
        asyncio.run(supervise())
