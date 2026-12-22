"""Bilibili share targets and bounded input for one native QQ video-reading turn."""
import asyncio
import base64
import binascii
import contextlib
import json
import math
import os
import re
import signal
import time
import urllib.parse


READER = "/usr/lib/elysium-chat/bili-reader"
MAX_OUTPUT = 650 * 1024
VIDEO_ID = r"BV[A-Za-z0-9]{10}"
SHORT_HOSTS = {"b23.tv", "www.b23.tv"}
VIDEO_HOSTS = {"bilibili.com", "www.bilibili.com", "m.bilibili.com"}
FOLLOWUP = re.compile(r"视频|刚才那段|那个片段|几分几秒|哪个时间点|时间戳|第几分钟|画面里|what timestamp|in the video", re.I)


def target(url):
    """Return only a video identifier/page or a single short-link path; discard tracking."""
    if not isinstance(url, str) or len(url) > 2048 or re.search(r"[\s\\\x00-\x1f\x7f]", url):
        return None
    try:
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("https", "http") or parts.username is not None or parts.password is not None:
            return None
        if parts.port not in (None, 443 if parts.scheme == "https" else 80):
            return None
        pages = urllib.parse.parse_qs(parts.query, keep_blank_values=True).get("p", [])
        if pages and (len(pages) != 1 or not re.fullmatch(r"(?:[1-9][0-9]{0,3}|10000)", pages[0])):
            return None
        suffix = "?p=" + pages[0] if pages else ""
        if parts.hostname in VIDEO_HOSTS:
            match = re.fullmatch(r"/video/(" + VIDEO_ID + r")/?", parts.path)
            return "https://www.bilibili.com/video/" + match[1] + suffix if match else None
        if parts.hostname in SHORT_HOSTS and re.fullmatch(r"/[A-Za-z0-9]{1,64}/?", parts.path):
            return "https://b23.tv" + parts.path.rstrip("/") + suffix
    except ValueError:
        pass
    return None


def shared(text, link_pattern):
    for match in link_pattern.finditer(text):
        video = target(match[0].rstrip(".,;!?"))
        if video:
            return video
    # A standalone BV number is also a share. Never mine BV numbers from another site's URL.
    without_urls = link_pattern.sub(" ", text)
    match = re.search(r"(?<![A-Za-z0-9_/])(" + VIDEO_ID + r")(?![A-Za-z0-9])", without_urls)
    return "https://www.bilibili.com/video/" + match[1] if match else None


def source_for_job(job, rules, db, link_pattern):
    if job.topic or not rules.get("readWebPages"):
        return None
    current = shared(job.text, link_pattern)
    if current or not rules.get("memory") or not FOLLOWUP.search(job.spoken) or link_pattern.search(job.spoken):
        return current
    rows = db.execute("""SELECT text FROM messages WHERE account=? AND kind=? AND target=?
        AND sender_id=? AND direction='incoming' AND rowid<? AND ts>=? ORDER BY rowid DESC LIMIT 4""",
        (job.account, job.kind, job.target, job.sender, job.marker, int(time.time()) - 600))
    for (text,) in rows:
        video = shared(text, link_pattern)
        if video:
            return video
        if not FOLLOWUP.search(text):
            break
    return None


async def native_read(url, frames, cookie):
    args = [READER, url] + (["--frames"] if frames else [])
    process = await asyncio.create_subprocess_exec(*args, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, start_new_session=True)
    drained = False
    try:
        if cookie:
            process.stdin.write(cookie.encode("ascii"))
        process.stdin.close()
        payload = bytearray()
        while chunk := await process.stdout.read(32768):
            payload.extend(chunk)
            if len(payload) > MAX_OUTPUT:
                raise ValueError("video evidence too large")
        status = await process.wait()
        drained = True
        if status:
            raise ValueError("video unavailable")
        return json.loads(payload)
    finally:
        if not drained:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            await process.communicate()


def stamp(seconds):
    if type(seconds) not in (int, float) or not math.isfinite(seconds) or not 0 <= seconds < 604800:
        raise ValueError("invalid timestamp")
    minutes, seconds = divmod(int(seconds), 60)
    return f"{minutes:02}:{seconds:02}"


async def read(url, frames=False, cookie=""):
    base = {"source": "哔哩哔哩", "url": url}
    try:
        raw = await asyncio.wait_for(native_read(url, frames, cookie), timeout=40)
        if not isinstance(raw, dict) or not target(raw.get("url")) or not isinstance(raw.get("title"), str):
            raise ValueError("invalid video report")
        record = {**base, "url": target(raw["url"]), "title": raw["title"][:240],
                  "author": str(raw.get("author", ""))[:120], "page": raw["page"],
                  "part": str(raw.get("part", ""))[:240], "description": str(raw.get("description", ""))[:1200]}
        lines = raw.get("subtitles", [])
        if not isinstance(lines, list):
            raise ValueError("invalid subtitles")
        subtitles = [[stamp(line["seconds"]), line["text"][:160]] for line in lines[:180]
                     if isinstance(line, dict) and isinstance(line.get("text"), str) and line["text"].strip()]
        if sum(len(text) for _, text in subtitles) > 11000:
            # Preserve the end of the video and interior events when the timeline is dense.
            count = 11000 // 160
            subtitles = [subtitles[i * (len(subtitles) - 1) // (count - 1)] for i in range(count)]
            record["subtitleSampling"] = "已沿整段时间轴抽样"
        record["timedSubtitles"] = subtitles
        record["warnings"] = [s[:200] for s in raw.get("warnings", [])[:6] if isinstance(s, str)]
        images = []
        if frames:
            frame_source = raw.get("frameSource")
            if frame_source not in ("stream","preview"):
                frame_source = "preview"
            for item in raw.get("frames", [])[:4]:
                encoded = item.get("data")
                if item.get("mime") != "image/jpeg" or not isinstance(encoded, str) or len(encoded) > MAX_OUTPUT:
                    continue
                jpeg = base64.b64decode(encoded, validate=True)
                if not jpeg.startswith(b"\xff\xd8\xff") or not jpeg.endswith(b"\xff\xd9"):
                    continue
                label = "实际视频画面 " if frame_source == "stream" else "播放进度预览画面 "
                images.extend([{"type": "text", "text": label + stamp(item["seconds"])},
                               {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + encoded}}])
            if images:
                record["frameSource"] = frame_source
        return record, images
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, asyncio.TimeoutError, binascii.Error):
        return {**base, "warnings": ["此次未取得可读的视频材料。"]}, []


def evidence_text(record, with_frames):
    return json.dumps({"type": "bilibili_video_evidence", "material": record,
                       "previewFramesAttached": with_frames and record.get("frameSource") != "stream",
                       "decodedFramesAttached": with_frames and record.get("frameSource") == "stream",
                       "audioTranscribed": False}, ensure_ascii=False)


async def public_text(url):
    video = target(url)
    if not video:
        return None
    record, _ = await read(video)
    return {"source": "B站公开视频资料", "content": evidence_text(record, False)}
