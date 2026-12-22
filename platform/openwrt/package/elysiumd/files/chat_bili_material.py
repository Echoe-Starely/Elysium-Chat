"""Read bounded, source-linked subtitle cues for one verified Bilibili video part."""
import hashlib
import json
import re
import time
from urllib.parse import quote, urlencode, urlsplit


API = "api.bilibili.com"
MAX_MATERIAL_BODY = 2 * 1024 * 1024
MAX_SUBTITLE_METADATA = 128 * 1024
SUBTITLE_HOSTS = frozenset(("i0.hdslb.com", "i1.hdslb.com", "i2.hdslb.com", "aisubtitle.hdslb.com",
                           "subtitle.bilibili.com", "aisubtitle.bilibili.com"))
MAX_CUES = 32
MAX_TIME = 7 * 86400
# The WBI protocol permutes two 32-character image keys from web-interface/nav.
WBI_ORDER = (46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
             27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13)


class MaterialError(Exception):
    def __init__(self, code="bili_material_unavailable", *, retryable=False):
        super().__init__(code)
        self.code = code
        self.retryable = retryable


def _http_failure(status):
    return MaterialError(retryable=status in (408, 429) or 500 <= status < 600)


def wbi_key(images):
    if not isinstance(images, dict):
        raise MaterialError()
    keys = []
    for field in ("img_url", "sub_url"):
        url = images.get(field)
        if not isinstance(url, str):
            raise MaterialError()
        match = re.fullmatch(r"https?://[^/?#]+/(?:[^/?#]+/)*([A-Fa-f0-9]{32})\.[A-Za-z0-9]+", url)
        if match is None:
            raise MaterialError()
        keys.append(match[1])
    joined = "".join(keys)
    return "".join(joined[index] for index in WBI_ORDER)


def wbi_signature(params, key, now):
    values = {name: re.sub(r"[!'()*]", "", str(value)) for name, value in params.items()}
    timestamp = int(now())
    query = urlencode(sorted({**values, "wts": timestamp}.items()), quote_via=quote)
    signature = hashlib.md5((query + key).encode("ascii"), usedforsecurity=False).hexdigest()
    return query, timestamp, signature


def signed_api(path, params, key, fetch, headers, now):
    query, _, signature = wbi_signature(params, key, now)
    return _api_data(fetch(API, f"{path}?{query}&w_rid={signature}", headers))


def _api_data(response):
    body = _json(response)
    if type(body.get("code")) is not int:
        raise MaterialError()
    if body["code"] == -101:
        raise MaterialError("bili_signed_out")
    if body["code"] != 0 or not isinstance(body.get("data"), dict):
        raise MaterialError()
    return body["data"]


def _json(response):
    if response.status != 200 or len(response.body) > MAX_MATERIAL_BODY:
        raise _http_failure(response.status)
    try:
        value = json.loads(response.body)
    except (UnicodeError, ValueError, RecursionError):
        raise MaterialError() from None
    if not isinstance(value, dict):
        raise MaterialError()
    return value


def _cid_for(view, page):
    pages = view.get("pages")
    if pages is None and page == 1 and view.get("videos", 1) == 1:
        selected = view
    else:
        if not isinstance(pages, list) or len(pages) > 1000:
            raise MaterialError()
        matches = [part for part in pages if isinstance(part, dict)
                   and type(part.get("page")) is int and part["page"] == page]
        if len(matches) != 1:
            raise MaterialError()
        selected = matches[0]
    cid = selected.get("cid")
    if type(cid) not in (int, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", str(cid)):
        raise MaterialError()
    return str(cid)


def _cdn_address(raw):
    if (not isinstance(raw, str) or len(raw) > 4096 or not raw.isascii()
            or re.search(r"[\x00-\x20\x7f\\]", raw)):
        return None
    try:
        url = urlsplit("https:" + raw if raw.startswith("//") else raw)
    except ValueError:
        return None
    if (url.scheme != "https" or url.netloc not in SUBTITLE_HOSTS
            or not url.path.startswith("/") or url.path.startswith("//") or url.fragment):
        return None
    return url.netloc, url.path + ("?" + url.query if url.query else "")


def _select_track(subtitle):
    if not isinstance(subtitle, dict) or subtitle.get("need_login_subtitle") is True:
        raise MaterialError()
    tracks = subtitle.get("subtitles")
    if not isinstance(tracks, list) or len(tracks) > 100:
        raise MaterialError()
    if not tracks:
        return None
    available = []
    for track in tracks:
        if not isinstance(track, dict):
            continue
        lan = track.get("lan")
        address = _cdn_address(track.get("subtitle_url"))
        if address is None or not isinstance(lan, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", lan):
            continue
        preferences = (lan == "zh-CN", lan == "zh" or lan.startswith("zh-"), lan == "ai-zh", lan == "ai-en")
        rank = next((index for index, matches in enumerate(preferences) if matches), len(preferences))
        available.append((rank, lan, address))
    if not available:
        raise MaterialError()
    _, lan, address = min(available, key=lambda row: row[0])
    return lan, address


def _varint(raw, offset):
    value = 0
    for shift in range(0, 64, 7):
        if offset >= len(raw):
            raise MaterialError()
        byte = raw[offset]
        offset += 1
        if shift == 63 and byte > 1:
            raise MaterialError()
        value |= (byte & 127) << shift
        if byte < 128:
            return value, offset
    raise MaterialError()


def _proto_fields(raw):
    offset = 0
    for _ in range(256):
        if offset == len(raw):
            return
        tag, offset = _varint(raw, offset)
        number, wire = tag >> 3, tag & 7
        if not 1 <= number < 2 ** 29:
            raise MaterialError()
        if wire == 0:
            value, offset = _varint(raw, offset)
        else:
            if wire == 2:
                size, offset = _varint(raw, offset)
            elif wire in (1, 5):
                size = 8 if wire == 1 else 4
            else:
                raise MaterialError()
            end = offset + size
            if end > len(raw):
                raise MaterialError()
            value, offset = raw[offset:end], end
        yield number, wire, value
    if offset != len(raw):
        raise MaterialError()


def _proto_tracks(raw):
    data = None
    for field, wire, value in _proto_fields(raw):
        if field != 1 or wire != 2 or data is not None:
            raise MaterialError()
        data = value
    if raw == b"\x0a\x00":
        return []
    if not data:
        raise MaterialError()
    tracks = []
    for field, wire, value in _proto_fields(data):
        if field != 3:
            continue
        if wire != 2 or len(tracks) >= 100:
            raise MaterialError()
        track = {}
        for attribute, attribute_wire, item in _proto_fields(value):
            if attribute not in (3, 5):
                continue
            name, maximum = ("lan", 32) if attribute == 3 else ("subtitle_url", 4096)
            if name in track or attribute_wire != 2 or not 0 < len(item) <= maximum:
                raise MaterialError()
            try:
                track[name] = item.decode("utf-8")
            except UnicodeError:
                raise MaterialError() from None
        if len(track) != 2:
            raise MaterialError()
        tracks.append(track)
    if not tracks:
        raise MaterialError()
    return tracks


def _first_page_track(view, cid, fetch, headers):
    aid = view.get("aid")
    if (type(aid) not in (str, int) or not re.fullmatch(r"[1-9][0-9]{0,19}", str(aid))
            or str(view.get("cid", cid)) != cid):
        raise MaterialError()
    query = urlencode({"oid": cid, "pid": aid, "context_ext": '{"video_type":1}',
                       "type": 1, "cur_production_type": 0, "preferred_language": "ai-zh", "playlist_switch": 0})
    response = fetch(API, "/x/v2/subtitle/web/view?" + query, headers)
    if response.status != 200 or len(response.body) > MAX_SUBTITLE_METADATA:
        raise _http_failure(response.status)
    media_type = next((v.partition(";")[0].strip().lower() for k, v in response.headers
                       if k.lower() == "content-type"), "")
    if (media_type in ("application/octet-stream", "application/protobuf", "application/x-protobuf")
            and not response.body.startswith(b"{")):
        return _select_track({"subtitles": _proto_tracks(response.body)})
    data = _api_data(response)
    for field, expected in (("bvid", view["bvid"]), ("cid", cid), ("oid", cid), ("aid", aid), ("pid", aid)):
        if field in data and str(data[field]) != str(expected):
            raise MaterialError()
    return _select_track(data.get("subtitle"))


def _text(value, limit):
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split())[:limit].strip()
    return "" if re.search(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]", text) else text


def _cues(body):
    rows = body.get("body")
    if not isinstance(rows, list):
        raise MaterialError()
    cues = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        at, end = row.get("from"), row.get("to")
        if type(at) not in (int, float) or type(end) not in (int, float) or not 0 <= at <= end <= MAX_TIME:
            continue
        text = _text(row.get("content"), 300)
        if text:
            cues.add((at, end, text))
    if not cues:
        raise MaterialError()
    ordered = sorted(cues)
    if len(ordered) > MAX_CUES:
        ordered = [ordered[index * (len(ordered) - 1) // (MAX_CUES - 1)] for index in range(MAX_CUES)]
    return [{"at": at, "end": end, "text": text} for at, end, text in ordered]


def read_material(bvid, page, *, cookies, fetch, wbi_images, now=time.time, include_details=False):
    """Use tokens from an already verified nav response and its authenticated cookie set."""
    if (not isinstance(bvid, str) or not re.fullmatch(r"BV[A-Za-z0-9]{10}", bvid)
            or type(page) is not int or not 1 <= page <= 1000):
        raise MaterialError()
    key = wbi_key(wbi_images)
    url = f"https://www.bilibili.com/video/{bvid}/?p={page}"
    public = {"User-Agent": "Mozilla/5.0", "Referer": url}
    headers = {**public, "Cookie": "; ".join(f"{name}={value}" for name, value in cookies.items())}
    view = signed_api("/x/web-interface/wbi/view", {"bvid": bvid}, key, fetch, headers, now)
    title = _text(view.get("title"), 240)
    if view.get("bvid") != bvid or not title:
        raise MaterialError()
    cid = _cid_for(view, page)
    result = {"bvid": bvid, "page": page, "cid": cid, "title": title, "url": url, "language": "", "cues": []}
    if include_details:
        owner = view.get("owner")
        result["description"] = _text(view.get("desc"), 1200)
        result["author"] = _text(owner.get("name"), 120) if isinstance(owner, dict) else ""
        parts = view.get("pages")
        if isinstance(parts, list):
            result["part"] = next((_text(part.get("part"), 240) for part in parts
                                   if isinstance(part, dict) and part.get("page") == page), "")
    try:
        _subtitles(result, view, key, fetch, headers, public, now)
    except Exception as error:
        # Keep the original error type (including a transport or auth failure).
        error.reading_step = "subtitle"
        raise
    return result


def _subtitles(result, view, key, fetch, headers, public, now):
    bvid, cid, page = result["bvid"], result["cid"], result["page"]
    player = signed_api("/x/player/wbi/v2", {"bvid": bvid, "cid": cid}, key, fetch, headers, now)
    if str(player.get("cid", cid)) != cid or player.get("bvid", bvid) != bvid:
        raise MaterialError()
    track = _select_track(player.get("subtitle"))
    if track is None and page == 1:
        track = _first_page_track(view, cid, fetch, headers)
    if track:
        language, (host, path) = track
        result.update(language=language, cues=_cues(_json(fetch(host, path, public))))
