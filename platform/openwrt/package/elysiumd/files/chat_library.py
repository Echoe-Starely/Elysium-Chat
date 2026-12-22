"""Account-scoped, user-supplied image and sticker catalogue."""
import ctypes
import ctypes.util
import json
import os
import stat
import tempfile
import uuid
from pathlib import Path


class LibraryError(ValueError):
    pass


class Cipher:
    """Both backends implement RFC 8439 ChaCha20-Poly1305 with a 96-bit nonce."""
    def __init__(self, key):
        self.key = key
        try:
            from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
            from cryptography.exceptions import InvalidTag
        except ImportError:
            sodium_path = ctypes.util.find_library("sodium")
            if not sodium_path:
                raise LibraryError("运行环境缺少素材加密组件。")
            self.sodium = ctypes.CDLL(sodium_path)
            if self.sodium.sodium_init() < 0:
                raise LibraryError("素材加密组件无法初始化。")
            pointer, length = ctypes.c_void_p, ctypes.c_ulonglong
            self.sodium.crypto_aead_chacha20poly1305_ietf_encrypt.argtypes = [
                pointer, ctypes.POINTER(length), pointer, length, pointer, length, pointer, pointer, pointer]
            self.sodium.crypto_aead_chacha20poly1305_ietf_decrypt.argtypes = [
                pointer, ctypes.POINTER(length), pointer, pointer, length, pointer, length, pointer, pointer]
            self.native = None
        else:
            self.native = ChaCha20Poly1305(key)
            self.bad_tag = InvalidTag

    def seal(self, data, scope):
        nonce = os.urandom(12)
        if self.native is not None:
            return nonce + self.native.encrypt(nonce, data, scope)
        size = ctypes.c_ulonglong()
        out = ctypes.create_string_buffer(len(data) + 16)
        status = self.sodium.crypto_aead_chacha20poly1305_ietf_encrypt(
            out, ctypes.byref(size), data, len(data), scope, len(scope), None, nonce, self.key)
        if status or size.value != len(data) + 16:
            raise LibraryError("素材加密失败。")
        return nonce + out.raw

    def open(self, data, scope):
        if len(data) < 28:
            raise LibraryError("素材完整性校验失败。")
        nonce, encrypted = data[:12], data[12:]
        if self.native is not None:
            try:
                return self.native.decrypt(nonce, encrypted, scope)
            except self.bad_tag:
                raise LibraryError("素材完整性校验失败。") from None
        size = ctypes.c_ulonglong()
        out = ctypes.create_string_buffer(len(encrypted))
        status = self.sodium.crypto_aead_chacha20poly1305_ietf_decrypt(
            out, ctypes.byref(size), None, encrypted, len(encrypted), scope, len(scope), nonce, self.key)
        if status or size.value != len(encrypted) - 16:
            raise LibraryError("素材完整性校验失败。")
        return out.raw[:size.value]


class Library:
    def __init__(self, db, database_path):
        self.db = db
        self.key_path = Path(database_path).with_name("library.key")
        self.cipher = None
        db.execute("""CREATE TABLE IF NOT EXISTS library_assets(
                   account TEXT NOT NULL,id TEXT NOT NULL,bytes INTEGER NOT NULL,
                   metadata BLOB NOT NULL,content BLOB NOT NULL,PRIMARY KEY(account,id))""")

    def crypto(self, create=False):
        if self.cipher:
            return self.cipher
        if create and not self.key_path.exists() and not self.db.execute("SELECT 1 FROM library_assets LIMIT 1").fetchone():
            with tempfile.NamedTemporaryFile(dir=self.key_path.parent, delete=False) as f:
                temp_path = Path(f.name)
                try:
                    f.write(os.urandom(32))
                    f.flush()
                    os.fsync(f.fileno())
                    try:
                        os.link(temp_path, self.key_path)
                    except FileExistsError:
                        pass
                finally:
                    f.close()
                    temp_path.unlink()
        try:
            fd = os.open(self.key_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            with os.fdopen(fd, "rb") as f:
                key = f.read(33)
                if len(key) != 32 or not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                    raise LibraryError("素材库密钥不可用。")
        except OSError:
            raise LibraryError("素材库密钥不可用，请检查应用数据。") from None
        self.cipher = Cipher(key)
        return self.cipher

    @staticmethod
    def scope(account, ident):
        return f"elysium.chat/library/v1/{account}/{ident}/".encode("ascii")

    def list(self, account):
        rows = self.db.execute("SELECT id,bytes,metadata FROM library_assets WHERE account=? ORDER BY rowid", (account,))
        return [dict(id=row["id"], bytes=row["bytes"], **json.loads(self.crypto().open(
            row["metadata"], self.scope(account, row["id"]) + b"metadata"))) for row in rows]

    def add(self, account, name, description, kind, mime, raw):
        if (not isinstance(name, str) or not name.strip() or len(name) > 40
                or not isinstance(description, str) or len(description) > 200 or "\0" in name + description
                or kind not in ("sticker", "image", "reference")):
            raise LibraryError("请填写 1 至 40 字的素材名称，说明最多 200 字。")
        ident = uuid.uuid4().hex
        meta = json.dumps(dict(name=name.strip(), description=description.strip(), kind=kind, mime=mime),
                          ensure_ascii=False).encode("utf8")
        with self.db:
            count, size = self.db.execute("SELECT count(*),coalesce(sum(bytes),0) FROM library_assets WHERE account=?",
                                          (account,)).fetchone()
            if count >= 40 or size + len(raw) > 64 * 1024 * 1024:
                raise LibraryError("每个账号最多保存 40 份素材，合计最多 64 MiB。")
            cipher, scope = self.crypto(create=True), self.scope(account, ident)
            self.db.execute("INSERT INTO library_assets VALUES (?,?,?,?,?)",
                            (account, ident, len(raw), cipher.seal(meta, scope+b"metadata"), cipher.seal(raw, scope+b"image")))
        return ident

    def remove(self, account, ident):
        with self.db:
            result = self.db.execute("DELETE FROM library_assets WHERE account=? AND id=?", (account, ident))
            if not result.rowcount:
                raise LibraryError("当前账号没有这份素材。")

    def content(self, account, ident):
        row = self.db.execute("SELECT metadata, content FROM library_assets WHERE account=? AND id=?", (account, ident)).fetchone()
        if not row:
            raise LibraryError("所选素材已移除或账号已变化。")
        cipher, scope = self.crypto(), self.scope(account, ident)
        meta = json.loads(cipher.open(row["metadata"], scope+b"metadata"))
        return meta, cipher.open(row["content"], scope+b"image")
