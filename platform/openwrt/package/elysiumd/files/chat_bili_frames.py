"""Read bounded, timestamped JPEG evidence from the authorized P1 progressive MP4."""
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from urllib.parse import urlsplit

from chat_bili_material import MaterialError, _cid_for, signed_api, wbi_key
from chat_bili_media_range import cdn_range, https_get, local_media


FFMPEG = "/usr/libexec/elysium-chat/bili-ffmpeg"
MAX_MEDIA = 24 * 1024 * 1024
MAX_JPEG = 96 * 1024
MAX_SECONDS = 7 * 86400
CDN_TIMEOUT = 25
DECODE_TIMEOUT = 15


class _Oversized(Exception):
    pass


def _cdn_address(raw):
    if (not isinstance(raw, str) or len(raw) > 8192 or not raw.isascii()
            or re.search(r"[\x00-\x20\x7f\\]", raw)):
        return None
    try:
        url = urlsplit("https:" + raw if raw.startswith("//") else raw)
    except ValueError:
        return None
    # Some official PC playback responses still spell their default port as HTTP/80.
    # Upgrade that origin in memory; the transport below exclusively opens TLS connections on 443.
    host = url.netloc.removesuffix(":443" if url.scheme == "https" else ":80").lower()
    if (url.scheme not in ("http", "https") or not re.fullmatch(
            r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+bilivideo\.(?:com|cn)", host)
            or len(host) > 253 or not url.path.startswith("/") or url.path.startswith("//") or url.fragment):
        return None
    return host, url.path + ("?" + url.query if url.query else "")


def _addresses(link):
    backups = link.get("backup_url") or []
    if not isinstance(backups, list) or len(backups) > 16:
        raise MaterialError()
    selected = []
    for raw in [link.get("url"), *backups]:
        address = _cdn_address(raw)
        if address and address not in selected:
            selected.append(address)
    return sorted(selected, key=lambda address: not address[0].startswith("upos-"))[:2]


def _protected(data):
    return any(data.get(key) for key in ("is_preview", "isPreview", "is_drm", "isDrm", "need_vip", "drm",
                                         "drm_tech_type", "contentProtection", "content_protection",
                                         "ContentProtection", "widevine_pssh", "pssh", "protection_scheme"))


def _dash_part(play):
    dash = play.get("dash")
    if not isinstance(dash, dict) or _protected(dash):
        raise MaterialError()
    videos = dash.get("video")
    if not isinstance(videos, list) or not 1 <= len(videos) <= 64:
        raise MaterialError()
    millis, seconds = play.get("timelength"), dash.get("duration")
    if seconds is not None and (type(seconds) not in (float, int) or not 0 < seconds <= MAX_SECONDS):
        raise MaterialError()
    if millis is None and seconds is not None:
        millis = round(seconds * 1000)
    if (type(millis) is not int or not 0 < millis <= MAX_SECONDS * 1000
            or seconds is not None and abs(millis - seconds * 1000) > 2000):
        raise MaterialError()
    candidates = []
    for row in videos:
        if not isinstance(row, dict) or _protected(row):
            continue
        mime = row.get("mimeType", row.get("mime_type"))
        codec = row.get("codecs")
        codec_id = row.get("codecid", 7)
        if (mime != "video/mp4" or row.get("mime_type", mime) != mime or not isinstance(codec, str)
                or not re.fullmatch(r"avc[13](?:\.[0-9a-f]{6})?", codec.lower())
                or type(codec_id) is not int or codec_id != 7):
            continue
        width, height = row.get("width"), row.get("height")
        if (type(width) is not int or type(height) is not int or min(width, height) <= 0
                or width * height > 8388608):
            continue
        bandwidth = row.get("bandwidth")
        if type(bandwidth) is not int or bandwidth <= 0:
            bandwidth = 2**32
        link = {"url": row.get("baseUrl") or row.get("base_url"),
                "backup_url": row.get("backupUrl") or row.get("backup_url"), "size": row.get("size")}
        if _addresses(link):
            candidates.append(((min(width, height) > 480, bandwidth, width * height), link))
    if not candidates:
        raise MaterialError()
    return min(candidates, key=lambda item: item[0])[1], millis


def _download(host, path, referer, sink):
    # Keep authenticated API traffic separate. Signed media addresses and bytes never leave this worker.
    deadline = time.monotonic() + CDN_TIMEOUT
    with https_get(host, path, {"Referer": referer, "User-Agent": "Mozilla/5.0"}, deadline) as response:
        if response.status != 200 or response.getheader("Content-Encoding", "identity").lower() != "identity":
            raise MaterialError()
        size = response.length
        if size is not None and size > MAX_MEDIA:
            raise _Oversized(size)
        while True:
            chunk = response.read(min(65536, MAX_MEDIA + 1 - sink.tell()))
            if time.monotonic() >= deadline:
                raise MaterialError("bili_network")
            if not chunk:
                break
            sink.write(chunk)
            if sink.tell() > MAX_MEDIA:
                raise _Oversized(None)
        if size is not None and sink.tell() != size:
            raise MaterialError()


def _extract(media, duration, *, executable=FFMPEG, image_size=480, quality=5):
    # The input is seekable, private and unlinked. Force the local MOV demuxer and disable external references.
    media.flush()
    return _decode(f"/proc/self/fd/{media.fileno()}", duration, time.monotonic() + DECODE_TIMEOUT,
                   executable=executable, pass_fds=(media.fileno(),), image_size=image_size, quality=quality)


def _decode(source, duration, deadline, *, executable=FFMPEG, pass_fds=(), image_size=480, quality=5):
    protocols = "file" if pass_fds else "http,tcp"
    environment = {key: value for key, value in os.environ.items() if key.lower() not in ("http_proxy", "all_proxy")}
    with tempfile.TemporaryDirectory(prefix="bili-frames-") as directory:
        folder = Path(directory)
        images = {}
        for index in range(3):
            seek = (2 * index + 1) * duration / 6
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise MaterialError()
            # The image2 output name records the decoded presentation timestamp in milliseconds.
            arguments = [executable, "-nostdin", "-hide_banner", "-loglevel", "error", "-xerror",
                         "-max_error_rate", "0", "-err_detect", "explode", "-copyts",
                         "-ss", f"{seek:.3f}", "-protocol_whitelist", protocols, "-f", "mov",
                         "-enable_drefs", "0", "-use_absolute_path", "0", "-max_alloc", "67108864",
                         "-threads", "1", "-max_pixels", "8388608", "-i", source,
                         "-map", "0:V:0", "-an", "-sn", "-dn", "-frames:v", "1", "-filter_threads", "1",
                         "-vf", (f"scale='min({image_size},iw)':'min({image_size},ih)':force_original_aspect_ratio=decrease"
                                 ":force_divisible_by=2:flags=bicubic+accurate_rnd+bitexact"),
                         "-c:v", "mjpeg", "-threads", "1", "-q:v", str(quality), "-pix_fmt", "yuvj420p",
                         "-vsync", "0", "-enc_time_base", "1:1000", "-f", "image2", "-frame_pts", "1",
                         str(folder / f"{index}-%d.jpg")]
            try:
                process = subprocess.run(arguments, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL, pass_fds=pass_fds, env=environment, timeout=remaining)
            except (OSError, subprocess.TimeoutExpired):
                raise MaterialError() from None
            if process.returncode:
                raise MaterialError()
            files = list(folder.glob(f"{index}-*.jpg"))
            if not files:
                continue
            match = re.fullmatch(r"[0-2]-([0-9]{1,10})\.jpg", files[0].name)
            if len(files) != 1 or not match or not 4 < files[0].stat().st_size <= MAX_JPEG:
                raise MaterialError()
            at = int(match[1]) / 1000
            if at > duration + 0.5 or at + 0.01 < seek:
                raise MaterialError()
            jpeg = files[0].read_bytes()
            files[0].unlink()
            if not jpeg.startswith(b"\xff\xd8") or not jpeg.endswith(b"\xff\xd9"):
                raise MaterialError()
            images[at] = jpeg
    if not images:
        raise MaterialError()
    return [{"at": at, "jpeg": jpeg} for at, jpeg in sorted(images.items())]


def read_frames(bvid, page, cid, *, cookies, fetch, wbi_images, now=time.time,
                download=_download, extract=_extract, range_fetch=cdn_range, decode_range=_decode):
    if (not isinstance(bvid, str) or not re.fullmatch(r"BV[A-Za-z0-9]{10}", bvid) or type(page) is not int
            or page != 1 or not isinstance(cid, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", cid)):
        raise MaterialError()
    referer = f"https://www.bilibili.com/video/{bvid}/?p=1"
    headers = {"User-Agent": "Mozilla/5.0", "Referer": referer,
               "Cookie": "; ".join(f"{k}={v}" for k, v in cookies.items())}
    key = wbi_key(wbi_images)
    view = signed_api("/x/web-interface/wbi/view", {"bvid": bvid}, key, fetch, headers, now)
    if view.get("bvid") != bvid or _cid_for(view, page) != cid:
        raise MaterialError()
    def playback(quality):
        params = {"bvid": bvid, "cid": cid, "qn": quality, "fnval": 1, "platform": "pc", "otype": "json"}
        if quality == 80:
            params["high_quality"] = 1
        data = signed_api("/x/player/wbi/playurl", params, key, fetch, headers, now)
        if (str(data.get("cid", cid)) != cid or data.get("bvid", bvid) != bvid or _protected(data)):
            raise MaterialError()
        return data
    play = playback(16)
    first = play
    # Retry the upstream PC quality request only after a successful, non-preview playback response.
    if (not play.get("durl") and isinstance(play.get("dash"), dict)
            and isinstance(play["dash"].get("video"), list) and play["dash"]["video"]):
        if (_protected(play["dash"]) or all(isinstance(row, dict) and _protected(row)
                                           for row in play["dash"]["video"])):
            raise MaterialError()
        play = playback(80)
    result = {"bvid": bvid, "page": page, "cid": cid, "frames": []}
    links = play.get("durl")
    if links:
        if not isinstance(links, list) or len(links) != 1:
            raise MaterialError()
        link = links[0]
        if not isinstance(link, dict) or link.get("order", 1) != 1 or _protected(link):
            raise MaterialError()
        length = link.get("length", play.get("timelength"))
    else:
        if isinstance(play.get("dash"), dict) and _protected(play["dash"]):
            raise MaterialError()
        try:
            link, length = _dash_part(first)
        except MaterialError:
            if first is play:
                raise
            link, length = _dash_part(play)
    size = link.get("size")
    if ((size is not None and (type(size) is not int or size <= 0))
            or type(length) is not int or not 0 < length <= MAX_SECONDS * 1000):
        raise MaterialError()
    addresses = _addresses(link)
    if not addresses:
        raise MaterialError()
    def range_frames(total):
        with local_media(addresses, total, referer, MAX_MEDIA, fetch=range_fetch) as (source, deadline):
            result["frames"] = decode_range(source, length / 1000, deadline)
        return result
    try:
        if size and size > MAX_MEDIA:
            return range_frames(size)
        with tempfile.TemporaryFile() as media:
            for address in addresses:
                try:
                    download(*address, referer, media)
                    break
                except MaterialError as error:
                    # Only retry an alternate official origin before any media bytes were received.
                    if error.code != "bili_network" or media.tell() or address == addresses[-1]:
                        raise
            if media.tell() > MAX_MEDIA:
                raise MaterialError()
            if size is not None and media.tell() != size:
                raise MaterialError()
            media.seek(0)
            if media.read(8)[4:] != b"ftyp":
                raise MaterialError()
            result["frames"] = extract(media, length / 1000)
    except _Oversized as error:
        # A previously unknown Content-Length was obtained from headers, before spending any body bytes.
        if size is None and isinstance(error.args[0], int):
            return range_frames(error.args[0])
        raise MaterialError() from None
    except OSError:
        raise MaterialError() from None
    return result
