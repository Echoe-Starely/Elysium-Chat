"""Bilibili QR authorization service for the management gateway."""
from __future__ import annotations

import asyncio
import ctypes
import json
import os
import re
import socket
import stat
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

# OpenWrt launches the entry point with Python's isolated mode enabled.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import chat_app_runtime
import chat_fish_relay
import chat_bili_publish_client
import chat_qq_account_reads
from chat_bili_auth import BV_ID, BiliAuthError, BiliQrAuth, POLL_INTERVAL
from chat_bili_fish import BiliFish, FishStore
from chat_bili_fish_model import FishError
from chat_credential_vault import MAX_CREDENTIAL_BYTES, CredentialVault, SocialError

SERVICE_UID = 10005
APP_DATA = Path("/mnt/elysium-data/applications/elysium.chat")
SOCKET = Path("/var/run/elysium-bili/control.sock")
OPENWRT_SODIUM = "/usr/lib/libsodium.so.26"
MAX_REQUEST = 1024
# A shared QQ persona can contain 16,080 Unicode characters plus the model settings.
MAX_FISH_REQUEST = 100 * 1024
MAX_RELAY_REQUEST = 100 * 1024
RECOVERY_INTERVAL = 15
VERIFY_INTERVAL = 5 * 60
BILI_ACCOUNT = "bilibili"
PENDING = ("waiting", "scanned")
RECALL_CHECK_TIMEOUT = 210


class CredentialFile:
    def __init__(self, directory: Path, *, library_path: str | None = None):
        self.directory = directory
        self.path = directory / "credential.bin"
        self.key = directory / "bilibili-key"
        self.vault = CredentialVault(self.key, library_path=library_path)

    def _read(self, path, limit):
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(path, flags), "rb") as source:
            info = os.fstat(source.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) != 0o600 or not 0 < info.st_size <= limit):
                raise OSError("invalid Bilibili credential file")
            data = source.read(limit + 1)
        if len(data) != info.st_size:
            raise OSError("Bilibili credential file changed while reading")
        return data

    def _write(self, path, data):
        fd, temporary = tempfile.mkstemp(dir=self.directory, prefix=".credential-")
        try:
            with os.fdopen(fd, "wb") as output:
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, path)
            directory = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def load(self):
        try:
            sealed = self._read(self.path, MAX_CREDENTIAL_BYTES)
        except FileNotFoundError:
            return None
        except OSError:
            raise BiliAuthError("bili_storage") from None
        try:
            self._read(self.key, 64)
            return self.vault.open("bilibili", BILI_ACCOUNT, sealed)
        except (OSError, SocialError):
            raise BiliAuthError("bili_storage") from None

    def save(self, value):
        try:
            try:
                self._read(self.key, 64)
            except FileNotFoundError:
                if self.path.exists():
                    raise OSError("Bilibili key missing for existing credentials")
                self._write(self.key, os.urandom(32).hex().encode("ascii"))
            self._write(self.path, self.vault.seal("bilibili", BILI_ACCOUNT, value))
        except (OSError, SocialError):
            raise BiliAuthError("bili_credential_save") from None


class _ReadFailure(dict):
    """The shared read keeps local context without changing the public JSON error."""
    def __init__(self, error):
        super().__init__(status="error", error=error.code)
        cause = error.__cause__
        self.reading_step = getattr(cause, "reading_step", None)
        self.retryable = getattr(cause, "retryable", False)


class BiliDaemon:
    def __init__(self, auth, fish_store=None):
        self.auth = auth
        self.state = {"status": "reconnecting"}
        self.reconnect_error = None
        self.lock = asyncio.Lock()
        self.changed = asyncio.Event()
        self.active_read = None
        self.fish = (BiliFish(fish_store, self.account_uid, self.fish_discover, self.operate, self.verify_fish_account,
                              frames=self.fish_frames, publish=self.fish_publish)
                     if fish_store else None)

    def account_uid(self):
        phase = self.state["status"]
        if phase == "authorized":
            return self.state["uid"]
        if phase == "reconnecting":
            raise FishError(self.reconnect_error or "bili_login_pending")
        if phase in PENDING:
            raise FishError("bili_login_pending")
        if phase == "error":
            code = self.state["error"]
            aliases = {"bili_cookie_conflict": "bili_cookie_invalid", "bili_credential_save": "bili_storage",
                       "bili_qr_invalid": "bili_response_invalid", "bili_login_busy": "bili_login_pending"}
            raise FishError(aliases.get(code, code))
        return None

    def overview(self):
        status = self.state["status"]
        summary = {"status": status}
        if status == "authorized":
            uid = summary["uid"] = self.state["uid"]
            stage = self.fish.active_stage(uid) if self.fish is not None else None
            if stage is not None:
                summary["stage"] = stage
        return summary

    async def verify_fish_account(self, uid):
        if self.account_uid() != uid:
            return False
        previous = self.state
        await self.update()
        if self.state != previous:
            self.changed.set()
        return self.account_uid() == uid

    async def fish_discover(self, interests, request_id, page=1):
        key = ("discover", self.account_uid(), tuple(interests), request_id, page)
        return await self._shared_read(key, self.auth.discover, interests, request_id, *(() if page==1 else (page,)))

    async def fish_frames(self, bvid, page, cid):
        uid = self.account_uid()
        if uid is None:
            return {"status": "idle"}
        return await self._shared_read(("frames", uid, bvid, page, cid), self.auth.frames, bvid, page, cid, uid)

    async def fish_publish(self, uid, kind, record, text, at, reserve):
        async with self.lock:
            if self.account_uid() != uid:
                raise FishError("bili_uid_mismatch")
            prepared = await asyncio.to_thread(chat_bili_publish_client.prepare_request, self.auth,
                                               uid, kind, record, text, at)
            if prepared is None:
                return {"status": "failed"}
            if not reserve():
                return None
            return await asyncio.to_thread(chat_bili_publish_client.post_request, kind, prepared)

    async def _shared_read(self, key, operation, *args):
        if self.state["status"] in PENDING:
            return {"status": "error", "error": "bili_login_pending"}
        if self.active_read is None:
            self.active_read = (key, asyncio.create_task(self._read(operation, args)))
        active_key, task = self.active_read
        if key != active_key:
            return {"status": "error", "error": "bili_read_busy"}
        return await asyncio.shield(task)

    async def _read(self, operation, args):
        try:
            async with self.lock:
                if self.state["status"] in PENDING:
                    return {"status": "error", "error": "bili_login_pending"}
                previous = self.state
                try:
                    result = await asyncio.to_thread(operation, *args)
                except BiliAuthError as error:
                    result = _ReadFailure(error)
                    if error.verified_uid is not None:
                        self.state = {"status": "authorized", "uid": error.verified_uid}
                    elif error.code in ("bili_network", "bili_response_invalid"):
                        self.reconnect_error = error.code
                        self.state = {"status": "reconnecting"}
                    elif error.code in ("bili_uid_mismatch", "bili_identity_invalid",
                                        "bili_cookie_invalid", "bili_storage"):
                        self.state = result
                else:
                    self.state = {"status": "authorized", "uid": result["uid"]} if "uid" in result else result
                if self.state != previous:
                    self.changed.set()
                return result
        finally:
            self.active_read = None

    async def operate(self, data):
        if not isinstance(data, dict):
            raise ValueError("invalid Bilibili command")
        operation = data.get("op")
        if operation not in ("start", "cancel", "read", "status", "overview", "material"):
            raise ValueError("unknown Bilibili operation")
        keys = {"cancel": {"op", "challengeId"}, "material": {"op", "bvid", "page"}}.get(operation, {"op"})
        if data.keys() != keys:
            raise ValueError("invalid Bilibili command")
        if operation == "material" and (not isinstance(data["bvid"], str) or not BV_ID.fullmatch(data["bvid"])
                                        or type(data["page"]) is not int or not 1 <= data["page"] <= 1000):
            raise ValueError("invalid Bilibili video or page")
        if operation == "cancel" and (not isinstance(data["challengeId"], str)
                                      or not re.fullmatch(r"[0-9a-f]{32}", data["challengeId"])):
            raise ValueError("invalid Bilibili challenge")
        if operation == "status":
            return self.state
        if operation == "overview":
            return self.overview()
        if operation == "read":
            return await self._shared_read(("read",), self.auth.read)
        if operation == "material":
            bvid, page = data["bvid"], data["page"]
            return await self._shared_read(("material", bvid, page), self.auth.material, bvid, page)
        async with self.lock:
            if operation == "start":
                if self.state["status"] == "authorized":
                    return self.state
                try:
                    self.state = await asyncio.to_thread(self.auth.start)
                except BiliAuthError as error:
                    self.state = {"status": "error", "error": error.code}
                finally:
                    self.changed.set()
            elif self.state["status"] in PENDING:
                self.state = await asyncio.to_thread(self.auth.cancel, data["challengeId"])
                self.changed.set()
            return self.state

    async def update(self):
        async with self.lock:
            if self.state["status"] in ("reconnecting", "authorized"):
                try:
                    self.state = await asyncio.to_thread(self.auth.restore)
                except BiliAuthError as error:
                    if error.code in ("bili_network", "bili_response_invalid"):
                        self.reconnect_error = error.code
                        self.state = {"status": "reconnecting"}
                        return RECOVERY_INTERVAL if error.code == "bili_network" else VERIFY_INTERVAL
                    self.state = {"status": "error", "error": error.code}
            elif self.state["status"] in PENDING:
                try:
                    self.state = await asyncio.to_thread(self.auth.poll)
                except BiliAuthError as error:
                    if error.code != "bili_network":
                        self.state = {"status": "error", "error": error.code}
            if self.state["status"] == "authorized":
                return VERIFY_INTERVAL
            return POLL_INTERVAL if self.state["status"] in PENDING else None

    async def follow_login(self):
        while True:
            self.changed.clear()
            delay = await self.update()
            try:
                await asyncio.wait_for(self.changed.wait(), delay)
            except asyncio.TimeoutError:
                pass

    async def handle(self, reader, writer):
        try:
            peer = writer.get_extra_info("socket").getsockopt(
                socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
            if struct.unpack("3i", peer)[1] != 0:
                return
            try:
                line = await asyncio.wait_for(reader.readline(), 4)
                if not line.endswith(b"\n") or len(line) > MAX_RELAY_REQUEST:
                    raise ValueError("invalid Bilibili request")
                request = json.loads(line)
                if not isinstance(request, dict) or request.keys() != {"action", "data"}:
                    raise ValueError("invalid Bilibili request")
                if request["action"] == "bilibili-fish" and self.fish is not None and len(line) <= MAX_FISH_REQUEST:
                    data = request["data"]
                    body = self.fish.operate(data)
                elif request["action"] == "bilibili-fish-public" and self.fish is not None and len(line) <= MAX_REQUEST:
                    body = self.fish.public_today(request["data"])
                elif request["action"] == "fish-relay-compose":
                    body = await chat_fish_relay.compose(request["data"])
                elif request["action"] == "bilibili-auth" and len(line) <= MAX_REQUEST:
                    body = await self.operate(request["data"])
                else:
                    raise ValueError("invalid Bilibili request")
                reply = {"status": 200, "body": body}
            except FishError as error:
                reply = {"status": 200, "body": {"status":"error", "error":error.code}}
            except (ValueError, UnicodeError, RecursionError, asyncio.TimeoutError):
                reply = {"status": 400, "body": {"error": "bili_request_invalid",
                                                 "message": "B 站请求格式无效。"}}
            writer.write(json.dumps(reply, separators=(",", ":")).encode("ascii") + b"\n")
            await writer.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except ConnectionError:
                pass


def _private_directory(path, parent_fd=None):
    created = False
    try:
        os.mkdir(path, mode=0o700, dir_fd=parent_fd)
        created = True
    except FileExistsError:
        pass
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
    try:
        info = os.fstat(fd)
        if info.st_uid == 0 and stat.S_IMODE(info.st_mode) == 0o700 and not os.listdir(fd):
            # Recover an empty directory interrupted between mkdir and fchown.
            os.fchown(fd, SERVICE_UID, SERVICE_UID)
            os.fsync(fd)
            info = os.fstat(fd)
        if (info.st_uid != SERVICE_UID or info.st_gid != SERVICE_UID
                or stat.S_IMODE(info.st_mode) != 0o700):
            raise OSError("invalid private Bilibili directory")
        if parent_fd is not None:
            if info.st_dev != os.fstat(parent_fd).st_dev:
                raise OSError("Bilibili data is not on the verified application volume")
            if created:
                os.fsync(parent_fd)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _open_application_data():
    verify = ["/usr/sbin/elysiumd", "--application-data-directory", "elysium.chat"]
    subprocess.run(verify, check=True, stdout=subprocess.DEVNULL, timeout=10)
    fd = os.open(APP_DATA, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        result = subprocess.check_output(verify, timeout=10).decode().strip()
        pinned = os.fstat(fd)
        named = os.stat(APP_DATA, follow_symlinks=False)
        if result != str(APP_DATA) or (pinned.st_dev, pinned.st_ino) != (named.st_dev, named.st_ino):
            raise OSError("application data location changed")
        return fd
    except BaseException:
        os.close(fd)
        raise


async def serve(directory):
    credentials = CredentialFile(directory, library_path=OPENWRT_SODIUM)
    daemon = BiliDaemon(BiliQrAuth(load_credentials=credentials.load,
                                  save_credentials=credentials.save),
                        FishStore(directory, credentials._read, credentials._write))
    server = await chat_app_runtime.listen(daemon.handle, SOCKET, limit=MAX_RELAY_REQUEST)
    async with server, asyncio.TaskGroup() as tasks:
        tasks.create_task(chat_qq_account_reads.listen(daemon))
        tasks.create_task(daemon.follow_login())
        await server.serve_forever()


def main():
    import fcntl

    if os.getuid() != 0 or os.geteuid() != 0:
        raise OSError("Bilibili service requires privileged setup")
    os.umask(0o077)
    app = _open_application_data()
    try:
        directory = _private_directory("bili-runtime", app)
    finally:
        os.close(app)
    ipc = _private_directory(SOCKET.parent)
    try:
        lock = os.open("daemon.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=ipc)
        info = os.fstat(lock)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o600:
            raise OSError("invalid Bilibili service lock")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        os.close(ipc)
    try:
        os.setgroups([])
        os.setgid(SERVICE_UID)
        os.setuid(SERVICE_UID)
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(38, 1, 0, 0, 0) != 0:  # PR_SET_NO_NEW_PRIVS
            raise OSError(ctypes.get_errno(), "could not prevent privilege escalation")
        asyncio.run(serve(Path(f"/proc/self/fd/{directory}")))
    finally:
        os.close(lock)
        os.close(directory)


if __name__ == "__main__":
    main()
