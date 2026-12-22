"""Bounded QQ media handling. Browser and OneBot inputs never name a local file."""
import asyncio
import base64
import binascii
import http.client
import io
import json
import re
import struct
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from pathlib import Path


IMAGE_LIMIT = 4 * 1024 * 1024
VIDEO_LIMIT = 32 * 1024 * 1024
CACHE_LIMIT = 96 * 1024 * 1024
DATA_URL = re.compile(r"data:(image/(?:gif|png|jpeg|webp));base64,([A-Za-z0-9+/=]+)")
MEDIA_ID = re.compile(r"[0-9a-f]{32}")
FACE_ID = re.compile(r"(?:0|[1-9][0-9]{0,4})")
IMG_TYPES = ("image", "sticker", "video")
LEGACY = "［非文本消息］"


class MediaError(ValueError):
    pass


def image_type(raw):
    if not raw or len(raw) > IMAGE_LIMIT:
        raise MediaError("媒体超过 4 MiB 或内容为空。")
    if (raw.startswith(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR") and raw.endswith(b"\0\0\0\0IEND\xae\x42\x60\x82")
            and len(raw) >= 57):
        mime = "image/png"
        width, height = struct.unpack(">II", raw[16:24])
        offset, chunks, pixels = 8, 0, False
        while offset + 12 <= len(raw) and chunks < 16384:
            block = int.from_bytes(raw[offset:offset+4], "big")
            end = offset + 12 + block
            if end > len(raw):
                break
            if binascii.crc32(raw[offset+4:end-4]) != int.from_bytes(raw[end-4:end], "big"):
                raise MediaError("PNG 图片内容损坏。")
            pixels |= raw[offset+4:offset+8] == b"IDAT" and block > 0
            chunks += 1
            offset = end
        if offset != len(raw) or not pixels:
            raise MediaError("PNG 图片内容损坏。")
    elif raw[:6] in (b"GIF87a", b"GIF89a") and raw.endswith(b";") and len(raw) >= 25:
        mime = "image/gif"
        width, height = struct.unpack("<HH", raw[6:10])
    elif (raw[:4] == b"RIFF" and raw[8:12] == b"WEBP" and raw[12:16] in (b"VP8 ", b"VP8L", b"VP8X")
          and len(raw) >= 26 and int.from_bytes(raw[4:8], "little") + 8 <= len(raw)):
        mime = "image/webp"
        if raw[12:16] == b"VP8X":
            width, height = (int.from_bytes(raw[24:27], "little") + 1, int.from_bytes(raw[27:30], "little") + 1)
        elif raw[12:16] == b"VP8L" and raw[20] == 47:
            packed = int.from_bytes(raw[21:25], "little")
            width, height = (packed & 16383) + 1, (packed >> 14 & 16383) + 1
        elif raw[12:16] == b"VP8 " and raw[23:26] == b"\x9d\x01\x2a":
            width, height = int.from_bytes(raw[26:28], "little") & 16383, int.from_bytes(raw[28:30], "little") & 16383
        else:
            raise MediaError("WebP 图片格式无效。")
    elif raw.startswith(b"\xff\xd8\xff") and raw.endswith(b"\xff\xd9"):
        mime, width, height = "image/jpeg", 0, 0
        pos = 2
        while pos + 4 <= len(raw) and raw[pos] == 255:
            marker = raw[pos + 1]
            if marker == 255:
                pos += 1
                continue
            size = int.from_bytes(raw[pos+2:pos+4], "big")
            if size < 2 or pos + size + 2 > len(raw):
                break
            if marker in (192, 193, 194, 195, 197, 198, 199, 201, 202, 203, 205, 206, 207) and size >= 8:
                height, width = struct.unpack(">HH", raw[pos+5:pos+9])
                break
            pos += size + 2
    else:
        raise MediaError("请选择 PNG、JPEG、GIF 或 WebP 图片。")
    if not (0 < width <= 16384 and 0 < height <= 16384 and width * height <= 40_000_000):
        raise MediaError("图片尺寸无效或过大。")
    return mime


def upload(value):
    if not isinstance(value, str) or len(value) > 4 * ((IMAGE_LIMIT + 2) // 3) + 64:
        raise MediaError("图片超过 4 MiB 或数据格式无效。")
    match = DATA_URL.fullmatch(value)
    if not match:
        raise MediaError("图片数据格式无效。")
    try:
        raw = base64.b64decode(match[2], validate=True)
    except binascii.Error:
        raise MediaError("图片数据格式无效。") from None
    if image_type(raw) != match[1]:
        raise MediaError("图片内容与文件类型不符。")
    return match[1], raw


def cdn(value):
    if not isinstance(value, str) or len(value) > 8192 or not value or re.search(r"[\s\\\x00-\x1f\x7f]", value):
        return ""
    try:
        url = urllib.parse.urlsplit(value)
        host = url.hostname or ""
        if (url.scheme not in ("http", "https") or url.username is not None or url.password is not None
                or url.fragment or url.port not in (None, 80 if url.scheme == "http" else 443)):
            return ""
    except ValueError:
        return ""
    if not (host == "qpic.cn" or host.endswith(".qpic.cn") or host in
            ("multimedia.nt.qq.com", "multimedia.nt.qq.com.cn", "grouptalk.c2c.qq.com", "video.store.qq.com",
             "gxh.vip.qq.com", "wa.qq.com")):
        return ""
    if host == "wa.qq.com" and not re.fullmatch(r"/qgif-web-permanent/sysemoji/v1/singleres/[0-9]+_base_[0-9]+\.zip", url.path):
        return ""
    if host == "gxh.vip.qq.com" and not re.fullmatch(r"/club/item/parcel/item/[0-9A-Fa-f]{2}/[0-9A-Fa-f]{32}/raw300\.gif", url.path):
        return ""
    return urllib.parse.urlunsplit(("https", host, url.path, url.query, ""))


class CDNRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, newurl):
        approved = cdn(newurl)
        return super().redirect_request(request, fp, code, message, headers, approved) if approved else None


def fetch(raw_url, limit):
    url = cdn(raw_url)
    if not url:
        raise MediaError("QQ 未提供可读取的媒体资源。")
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), CDNRedirect())
    with client.open(url, timeout=8) as response:
        if int(response.headers.get("Content-Length", 0)) > limit:
            raise MediaError("QQ 媒体文件过大。")
        raw = response.read(limit + 1)
    if not raw or len(raw) > limit:
        raise MediaError("QQ 媒体为空或超过大小限制。")
    return raw


def video_frames(raw):
    if len(raw) < 16 or len(raw) > VIDEO_LIMIT or raw[4:8] != b"ftyp":
        raise MediaError("未能读取受支持的 QQ 视频格式。")
    return sampled_frames(raw, "mov")


def sampled_frames(raw, demuxer):
    # The MOV demuxer needs a seekable input for files with a trailing index.
    # External data references are disabled; the sole input path is our own fd.
    with tempfile.TemporaryFile() as video:
        video.write(raw)
        video.seek(0)
        source = ["-max_alloc", "67108864", "-protocol_whitelist", "file,pipe", "-f", demuxer]
        if demuxer == "mov":
            source.extend(["-enable_drefs", "0"])
        probe = subprocess.run(["/usr/bin/ffprobe", "-v", "error", *source, "-select_streams", "v:0", "-show_entries",
                                "stream=width,height:format=duration", "-of", "json", "/proc/self/fd/0"],
                               stdin=video, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3)
        info = json.loads(probe.stdout)
        stream = next(iter(info.get("streams", [])), {})
        width, height = int(stream.get("width", 0)), int(stream.get("height", 0))
        length = float(info.get("format", {}).get("duration", 0))
        if not (0 < width <= 8192 and 0 < height <= 8192 and width * height <= 12_000_000 and 0 <= length <= 7200):
            raise MediaError("媒体规格超过预览范围。")
        frames = []
        for position in ([0, length * 0.5, length * 0.85] if length >= 0.15 else [0]):
            video.seek(0)
            cmd = ["/usr/bin/ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-threads", "1",
                   *source, "-ss", str(round(position, 3)), "-i", "/proc/self/fd/0", "-map", "0:v:0",
                   "-an", "-sn", "-dn", "-frames:v", "1", "-filter_threads", "1",
                   "-vf", "scale='min(640,iw)':'min(640,ih)':force_original_aspect_ratio=decrease",
                   "-threads", "1", "-f", "image2pipe", "-vcodec", "png", "pipe:1"]
            result = subprocess.run(cmd, stdin=video, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5)
            if not result.returncode and result.stdout and result.stdout not in frames and image_type(result.stdout) == "image/png":
                frames.append(result.stdout)
    if not frames:
        raise MediaError("无法提取媒体画面。")
    return frames


def catalogue():
    path = Path(__file__).with_name("qq-faces.json")
    if not path.is_file():
        project = Path(__file__).resolve().parents[5] if len(Path(__file__).resolve().parents) > 5 else None
        if project:
            path = project / "packages/contracts/src/qq-faces.json"
    try:
        return json.loads(path.read_bytes())["faces"]
    except FileNotFoundError:
        return {}


FACES = catalogue()


def face_segment(value):
    ident = str(value)
    if not FACE_ID.fullmatch(ident):
        raise MediaError("QQ 表情编号无效。")
    return {"type": "face", "id": ident, "label": FACES.get(ident, {}).get("name") or ("QQ 表情 " + ident)}


def capture(segment, source):
    kind = segment["type"]
    if kind == "face":
        archive = fetch(source, IMAGE_LIMIT)
        with zipfile.ZipFile(io.BytesIO(archive)) as file:
            member = file.getinfo("{id}/png/{id}.png".format(id=segment["id"]))
            if member.file_size > IMAGE_LIMIT or len(file.infolist()) > 64:
                raise MediaError("QQ 表情资源无效。")
            raw = file.read(member)
    elif kind == "video":
        first, *others = video_frames(fetch(source, VIDEO_LIMIT))
        return "image/png", first, others
    else:
        raw = fetch(source, IMAGE_LIMIT)
    return image_type(raw), raw, []


def public_label(value):
    # Never display a signed CDN URL, local path or other sender-controlled source.
    if isinstance(value, str) and not re.search(r"[/\\:\x00-\x1f]", value):
        return value.strip()[:80]
    return ""


def qq_segments(message):
    if isinstance(message, list):
        return message[:100]
    if not isinstance(message, str):
        return []
    # Decode escape sequences after separating actual CQ tags. Escaped literal
    # text such as &#91;CQ:at,...&#93; must not become a mention.
    def decode(value, parameter=False):
        if parameter:
            value = value.replace("&#44;", ",")
        return value.replace("&#91;", "[").replace("&#93;", "]").replace("&amp;", "&")
    parts, offset = [], 0
    message = message[:65536]
    for tag in re.finditer(r"\[CQ:([A-Za-z][A-Za-z0-9_-]{0,40})((?:,[^\]\r\n]{0,8192})?)\]", message):
        if offset < tag.start():
            parts.append({"type": "text", "data": {"text": decode(message[offset:tag.start()])}})
        fields = {}
        for field in tag[2][1:].split(","):
            key, separator, value = field.partition("=")
            if separator and key:
                fields[key] = decode(value, True)
        parts.append({"type": tag[1], "data": fields})
        offset = tag.end()
        if len(parts) >= 100:
            return parts[:100]
    if offset < len(message):
        parts.append({"type": "text", "data": {"text": decode(message[offset:])}})
    return parts[:100]


def card_url(kind, data, target):
    if kind == "share":
        return target(data.get("url"))
    payload = data.get("data")
    if isinstance(payload, str) and len(payload) <= 32768:
        try:
            payload = json.loads(payload)
        except (ValueError, RecursionError):
            return None
    meta = payload.get("meta") if isinstance(payload, dict) else None
    if not isinstance(meta, dict):
        return None
    for block_name in ("detail_1", "news"):
        block = meta.get(block_name)
        if isinstance(block, dict):
            url = target(block.get("qqdocurl")) or target(block.get("jumpUrl"))
            if url:
                return url
    return None


def incoming(parts, account, quote=None, share_target=None):
    segments, sources = [], {}
    remaining, images, mentioned, spoken = 4000, 0, False, []
    for piece in parts[:100]:
        if not isinstance(piece, dict) or not isinstance(piece.get("data"), dict):
            continue
        kind, data = piece.get("type"), piece["data"]
        if kind == "text" and remaining:
            text = data.get("text")
            if isinstance(text, str) and text:
                segments.append({"type": "text", "text": text[:remaining]})
                spoken.append(text[:remaining])
                remaining -= min(remaining, len(text))
        elif kind in ("json", "share") and share_target:
            url = card_url(kind, data, share_target)
            if url and len(url) + 2 <= remaining:
                segments.append({"type": "text", "text": " " + url + " "})
                remaining -= len(url) + 2
        elif kind == "at":
            whom = str(data.get("qq"))
            if whom == "all" or re.fullmatch("[1-9][0-9]{0,19}", whom):
                mentioned = mentioned or whom == account
                label = "本账号" if whom == account else "全体成员" if whom == "all" else whom
                segments.append({"type": "text", "text": "［@" + label + "］"})
        elif kind == "reply":
            ident = str(data.get("id"))
            if re.fullmatch("-?[0-9]{1,20}", ident):
                reference = quote(ident) if quote else None
                snippet = (" " + reference["text"][:160]) if reference else ""
                segments.append({"type": "text", "text": "［回复消息 " + ident + snippet + "］"})
                if reference and reference["direction"] == "outgoing":
                    mentioned = True
        elif kind in ("image", "mface", "face", "video") and images < 8:
            images += 1
            source = cdn(data.get("url")) or cdn(data.get("file"))
            if kind == "face":
                try:
                    segment = face_segment(data.get("id"))
                except MediaError:
                    continue
                source = cdn(FACES.get(segment["id"], {}).get("archive"))
            else:
                emoji = str(data.get("emoji_id", ""))
                market = re.fullmatch(r"[0-9a-fA-F]{32}", emoji)
                sticker = kind == "mface" or data.get("file") == "marketface" or market or str(data.get("sub_type")) == "1"
                segment = {"type": "video" if kind == "video" else "sticker" if sticker else "image"}
                label = public_label(data.get("summary"))
                if label:
                    segment["label"] = label
                if market and not source:
                    source = "https://gxh.vip.qq.com/club/item/parcel/item/%s/%s/raw300.gif" % (emoji[:2], emoji)
            if source:
                media_id = uuid.uuid4().hex
                segment["mediaId"] = media_id
                sources[media_id] = source
            segments.append(segment)
    return segments, sources, mentioned, "".join(spoken).strip()


def display(segments):
    names = {"image": "图片", "sticker": "表情包", "video": "视频", "face": "QQ 表情"}
    return "".join(part["text"] if part["type"] == "text" else "［" + (part.get("label") or names[part["type"]]) + "］"
                   for part in segments).strip()[:4000]


class Assets:
    def __init__(self, db):
        self.db, self.tasks = db, {}
        self.limit = asyncio.Semaphore(2)
        db.executescript("""
            CREATE TABLE IF NOT EXISTS media_assets(
              id TEXT PRIMARY KEY, account TEXT NOT NULL, kind TEXT NOT NULL, target TEXT NOT NULL,
              source TEXT NOT NULL, mime TEXT, bytes BLOB);
            CREATE TABLE IF NOT EXISTS media_links(
              message_row INTEGER NOT NULL, id TEXT NOT NULL, PRIMARY KEY(message_row,id));
            CREATE INDEX IF NOT EXISTS media_link_id ON media_links(id);
            CREATE TABLE IF NOT EXISTS video_frames(id TEXT, sequence INTEGER, bytes BLOB, PRIMARY KEY(id,sequence));
            CREATE TRIGGER IF NOT EXISTS forget_video_frames AFTER DELETE ON media_assets BEGIN
              DELETE FROM video_frames WHERE id=OLD.id;
            END;
            CREATE TRIGGER IF NOT EXISTS forget_message_assets AFTER DELETE ON messages BEGIN
              DELETE FROM media_links WHERE message_row=OLD.rowid;
            END;
            CREATE TRIGGER IF NOT EXISTS forget_unlinked_asset AFTER DELETE ON media_links BEGIN
              DELETE FROM media_assets WHERE id=OLD.id AND NOT EXISTS(SELECT 1 FROM media_links WHERE id=OLD.id);
            END;
        """)
        if "segments" not in {row[1] for row in db.execute("PRAGMA table_info(messages)")}:
            db.execute("ALTER TABLE messages ADD COLUMN segments TEXT")

    def save(self, row, account, kind, target, segments, sources, contents):
        self.db.execute("UPDATE messages SET segments=? WHERE rowid=?", (json.dumps(segments, ensure_ascii=False), row))
        for part in segments:
            ident = part.get("mediaId")
            if not ident:
                continue
            source = sources.get(ident, "")
            mime, raw = contents.get(ident, (None, None))
            self.db.execute("INSERT OR IGNORE INTO media_assets VALUES(?,?,?,?,?,?,?)",
                            (ident, account, kind, target, source, mime, raw))
            self.db.execute("INSERT OR IGNORE INTO media_links VALUES(?,?)", (row, ident))
        if contents:
            self.trim()

    def trim(self):
        total = self.db.execute("""SELECT (SELECT coalesce(sum(length(bytes)),0) FROM media_assets)
                                 + (SELECT coalesce(sum(length(bytes)),0) FROM video_frames)""").fetchone()[0]
        if total > CACHE_LIMIT:
            for ident, size in self.db.execute("""SELECT id,length(bytes) FROM media_assets WHERE bytes IS NOT NULL
                                                AND source != '' ORDER BY rowid""").fetchall():
                self.db.execute("UPDATE media_assets SET bytes=NULL,mime=NULL WHERE id=?", (ident,))
                others = self.db.execute("SELECT coalesce(sum(length(bytes)),0) FROM video_frames WHERE id=?", (ident,)).fetchone()[0]
                self.db.execute("DELETE FROM video_frames WHERE id=?", (ident,))
                total -= size + others
                if total <= CACHE_LIMIT:
                    break

    def find(self, account, kind, target, ident):
        return self.db.execute("SELECT * FROM media_assets WHERE id=? AND account=? AND kind=? AND target=?",
                               (ident, account, kind, target)).fetchone()

    def segment(self, account, kind, target, ident):
        row = self.db.execute("""SELECT m.segments FROM media_links l JOIN messages m ON m.rowid=l.message_row
            WHERE l.id=? AND m.account=? AND m.kind=? AND m.target=? LIMIT 1""", (ident, account, kind, target)).fetchone()
        return next((p for p in json.loads(row[0]) if p.get("mediaId") == ident), None) if row else None

    def extra_frames(self, ident):
        return [row[0] for row in self.db.execute("SELECT bytes FROM video_frames WHERE id=? ORDER BY sequence", (ident,))]

    def accepts_upload(self, size):
        occupied = self.db.execute("SELECT coalesce(sum(length(bytes)),0) FROM media_assets WHERE source=''").fetchone()[0]
        return occupied + size <= CACHE_LIMIT

    async def fetch(self, account, kind, target, part, authorized):
        key = (account, kind, target, part["mediaId"])
        row = self.find(*key)
        if not row or not authorized():
            raise MediaError("当前会话无权读取此媒体。")
        if row["bytes"]:
            return row["mime"], row["bytes"]
        if key not in self.tasks:
            if len(self.tasks) >= 12:
                raise MediaError("媒体正在读取，请稍后重试。")
            job = asyncio.create_task(self.resolve(key, part, row["source"], authorized))
            self.tasks[key] = job
            job.add_done_callback(lambda _: self.tasks.pop(key, None))
        result = await asyncio.shield(self.tasks[key])
        if not authorized() or not self.find(*key):
            raise MediaError("消息已清除或会话授权已变化。")
        return result

    async def resolve(self, key, part, source, authorized):
        try:
            async with self.limit:
                if not authorized():
                    raise MediaError("会话授权已变化。")
                mime, raw, frames = await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(None, capture, part, source), 30)
            if not authorized() or not self.find(*key):
                raise MediaError("消息已清除或会话授权已变化。")
            with self.db:
                self.db.execute("UPDATE media_assets SET mime=?,bytes=? WHERE id=? AND account=? AND kind=? AND target=?",
                                (mime, raw, key[3], *key[:3]))
                if frames:
                    self.db.executemany("INSERT OR REPLACE INTO video_frames VALUES(?,?,?)",
                                        [(key[3], seq, frame) for seq, frame in enumerate(frames)])
                self.trim()
            return mime, raw
        except (OSError, http.client.HTTPException, TimeoutError, asyncio.TimeoutError, ValueError, KeyError,
                zipfile.BadZipFile, subprocess.SubprocessError) as exc:
            raise MediaError("QQ 媒体暂时无法读取，请重试或重新取得原消息。") from exc
