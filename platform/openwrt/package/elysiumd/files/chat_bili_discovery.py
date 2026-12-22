"""Merge followed videos with a bounded search for the account's saved interests."""
import html
import re
from collections import OrderedDict

from chat_bili_auth import BV_ID, BiliAuthError, _label
from chat_bili_material import MaterialError, signed_api, wbi_key


def search_cards(data):
    rows = data.get("result")
    if not isinstance(rows, list):
        raise MaterialError("bili_feed_invalid")
    cards = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        bvid, title, author = (row.get(name) for name in ("bvid", "title", "author"))
        if not isinstance(bvid, str) or not BV_ID.fullmatch(bvid) or not isinstance(title, str) or not isinstance(author, str):
            continue
        try:
            title = _label(re.sub(r"</?em(?:\s+[^>]*)?>", "", html.unescape(title), flags=re.I), 240)
            author = _label(html.unescape(author), 80)
        except BiliAuthError:
            continue
        cards.setdefault(bvid, {"bvid": bvid, "title": title, "author": author,
                                "url": f"https://www.bilibili.com/video/{bvid}/"})
        if len(cards) == 5:
            break
    if rows and not cards:
        raise MaterialError("bili_feed_invalid")
    return list(cards.values())


class InterestSearch:
    def __init__(self):
        self.cache = OrderedDict()

    def candidates(self, following, *, uid, interests, request_id, cookies, images, fetch, now, monotonic,
                   following_error=None, page=1):
        if not interests:
            return following
        if type(page) is not int or not 1 <= page <= 3:
            raise ValueError("invalid discovery page")
        start = int(request_id[-8:], 16) % len(interests)
        terms = (interests + interests)[start:start + min(2, len(interests))]
        headers = {"User-Agent": "Mozilla/5.0", "Referer": "https://search.bilibili.com/",
                   "Cookie": "; ".join(f"{k}={v}" for k, v in cookies.items())}
        searched = []
        successes = 0
        error_code = "bili_feed_invalid"
        for term in terms:
            key = (uid, term, page)
            hit = self.cache.get(key)
            if hit and monotonic() < hit[0]:
                cards = hit[1]
                self.cache.move_to_end(key)
            else:
                try:
                    result = signed_api("/x/web-interface/wbi/search/type",
                                        {"keyword": term, "order": "totalrank", "page": page, "search_type": "video"},
                                        wbi_key(images), fetch, headers, now)
                    cards = search_cards(result)
                except (MaterialError, BiliAuthError) as error:
                    if error.code == "bili_signed_out":
                        raise
                    if error.code == "bili_network":
                        error_code = error.code
                    continue
                self.cache[key] = (monotonic() + 600, cards)
                self.cache.move_to_end(key)
                if len(self.cache) > 24:
                    self.cache.popitem(last=False)
            successes += 1
            searched.extend(cards)
        if not following and not searched and (following_error or successes < len(terms)):
            raise BiliAuthError(following_error or error_code)
        merged = {}
        for row in [*following[:10], *searched, *following[10:]]:
            merged.setdefault(row["bvid"], row)
        return list(merged.values())[:20]
