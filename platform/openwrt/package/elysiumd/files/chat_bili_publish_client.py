"""Publish one top-level Bilibili video comment or one ordinary scrolling danmaku."""
import http.client
import json
import socket
import threading
import time
from urllib.parse import urlencode

from chat_bili_auth import API, BV_ID, HTTP_TIMEOUT, MAX_BODY, UID, BiliAuthError, HttpResponse
from chat_bili_fish_actions import _line, _plain_preview
from chat_bili_material import MaterialError, _cid_for, signed_api, wbi_key, wbi_signature


def _result(status, receipt=""):
    return {"status": status, "receipt": receipt}


def _id(value):
    if type(value) in (int, str) and UID.fullmatch(str(value)):
        return str(value)
    return ""


def _post(path, headers, body):
    # The connection is fresh, pinned to the platform host, and never retried.
    connection = http.client.HTTPSConnection(API, timeout=HTTP_TIMEOUT)
    deadline = time.monotonic() + HTTP_TIMEOUT
    timer = None
    try:
        try:
            connection.connect()
        except (OSError, http.client.HTTPException):
            return None  # No HTTP request has been sent.
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        transport = connection.sock

        def expire():
            try:
                transport.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        timer = threading.Timer(remaining, expire)
        timer.daemon = True
        timer.start()
        connection.request("POST", path, body=body, headers=headers)
        with connection.getresponse() as response:
            payload = response.read(MAX_BODY + 1)
            if time.monotonic() >= deadline:
                raise TimeoutError()
            return HttpResponse(response.status, (), payload)
    finally:
        if timer is not None:
            timer.cancel()
        connection.close()


def _receipt(kind, response):
    if response is None:
        return _result("failed")
    if response.status != 200 or len(response.body) > MAX_BODY:
        return _result("unknown")
    try:
        body = json.loads(response.body)
    except (ValueError, UnicodeError, RecursionError):
        return _result("unknown")
    if not isinstance(body, dict) or type(body.get("code")) is not int:
        return _result("unknown")
    if body["code"] != 0:
        return _result("failed")
    data = body.get("data")
    if not isinstance(data, dict):
        return _result("unknown")
    if data.get("need_captcha") is True:
        return _result("failed")
    fields = ("rpid_str", "rpid") if kind == "comment" else ("dmid_str", "dmid")
    receipts = {_id(data[field]) for field in fields if field in data}
    if len(receipts) == 1 and "" not in receipts:
        return _result("sent", receipts.pop())
    return _result("unknown")


def prepare_request(auth, uid, kind, record, text, at):
    """Resolve the stored identity and watched part before authorizing a POST."""
    if (not isinstance(uid, str) or not UID.fullmatch(uid)
            or kind not in ("comment", "danmaku") or not isinstance(record, dict)
            or not _line(text, 300 if kind == "comment" else 100) or not _plain_preview(text)):
        return None
    bvid, page, cid = record.get("bvid"), record.get("page"), _id(record.get("cid"))
    if (not isinstance(bvid, str) or not BV_ID.fullmatch(bvid) or not cid
            or type(page) is not int or not 1 <= page <= 1000
            or (kind == "comment" and at is not None)
            or (kind == "danmaku" and (type(at) not in (int, float) or not 0 <= at < 2**31))):
        return None

    try:
        session = auth._verified_session()
        if not session or session[0] != uid:
            return None
        _, cookies, images = session
        headers = {"User-Agent": "Mozilla/5.0", "Referer": f"https://www.bilibili.com/video/{bvid}/?p={page}",
                   "Cookie": "; ".join(f"{name}={value}" for name, value in cookies.items())}
        key = wbi_key(images)
        view = signed_api("/x/web-interface/wbi/view", {"bvid": bvid}, key,
                          auth.fetch, headers, auth.now)
        aid = _id(view.get("aid"))
        if not aid or view.get("bvid") != bvid or _cid_for(view, page) != cid:
            return None
    except (BiliAuthError, MaterialError, OSError, ValueError, http.client.HTTPException):
        return None

    form = {"type": 1, "csrf": cookies["bili_jct"]}
    if kind == "comment":
        form.update(oid=aid, message=text, plat=1)
        _, timestamp, signature = wbi_signature(form, key, auth.now)
        path = f"/x/v2/reply/add?wts={timestamp}&w_rid={signature}"
    else:
        query, _, signature = wbi_signature({"csrf": cookies["bili_jct"], "web_location": 1315873}, key, auth.now)
        path = f"/x/v2/dm/post?{query}&w_rid={signature}"
        pages = view.get("pages")
        part = view if pages is None else next(row for row in pages if isinstance(row, dict)
                                               and type(row.get("page")) is int and row["page"] == page)
        duration = part.get("duration")
        if type(duration) is not int or not 0 <= at < duration:
            return None
        form.update(oid=cid, aid=aid, msg=text, progress=int(at * 1000), color=16777215,
                    fontsize=25, mode=1, pool=0)
    headers.update({"Origin": "https://www.bilibili.com", "Content-Type": "application/x-www-form-urlencoded"})
    return path, headers, urlencode(form).encode("ascii")


def post_request(kind, prepared):
    try:
        return _receipt(kind, _post(*prepared))
    except (OSError, http.client.HTTPException):
        # A server may commit the write before the connection interrupts.
        return _result("unknown")
