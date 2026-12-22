"""Private feedback on actual Bilibili reading records, scoped to their account."""
import re
import unicodedata

from chat_bili_fish_model import FishError


VALUES = ("more", "less")
HISTORY_LIMIT = 128
EXAMPLES_PER_VALUE = 8
BVID = re.compile(r"BV[A-Za-z0-9]{10}")


def _tokens(title):
    text = unicodedata.normalize("NFKC", title).casefold()
    words = set(re.findall(r"[a-z][a-z0-9]{1,}", text))
    for run in re.findall(r"[\u3400-\u9fff]{2,}", text):
        if len(run) == 2:
            words.add(run)
        else:
            words.update(run[i:i + 3] for i in range(len(run) - 2))
    return words


class ReadingFeedback:
    def __init__(self, store):
        self.store = store

    def entries(self, uid):
        rows = self.store.get(uid, "feedback")
        if rows is None:
            return []
        if not isinstance(rows, list) or len(rows) > HISTORY_LIMIT:
            raise FishError("bili_storage")
        seen = set()
        for row in rows:
            if (not isinstance(row, dict) or row.keys() != {"bvid", "title", "value"}
                    or not isinstance(row["bvid"], str) or not BVID.fullmatch(row["bvid"])
                    or row["bvid"] in seen or row["value"] not in VALUES
                    or not isinstance(row["title"], str) or not 0 < len(row["title"]) <= 240):
                raise FishError("bili_storage")
            seen.add(row["bvid"])
        return rows

    def visible(self, uid, records):
        ids = {row["bvid"] for row in records}
        return {row["bvid"]: row["value"] for row in self.entries(uid) if row["bvid"] in ids}

    def set(self, uid, records, bvid, value):
        if not isinstance(bvid, str) or not BVID.fullmatch(bvid) or value not in (*VALUES, "none"):
            raise ValueError("invalid reading feedback")
        source = next((row for row in records if row["bvid"] == bvid), None)
        if source is None:
            raise FishError("bili_feedback_record")
        rows = self.entries(uid)
        current = next((row["value"] for row in rows if row["bvid"] == bvid), "none")
        if current == value:
            return
        rows = [row for row in rows if row["bvid"] != bvid]
        if value != "none":
            rows.insert(0, {"bvid": bvid, "title": source["title"], "value": value})
        self.store.put(uid, "feedback", rows[:HISTORY_LIMIT])

    def for_selection(self, uid, candidates):
        rows = self.entries(uid)
        if not rows:
            return candidates, {}
        examples = {value: [r["title"] for r in rows if r["value"] == value][:EXAMPLES_PER_VALUE]
                    for value in VALUES}
        words = {value: [_tokens(title) for title in titles] for value, titles in examples.items()}
        skipped = {row["bvid"] for row in rows if row["value"] == "less"}

        def affinity(candidate):
            terms = _tokens(candidate["title"])
            def closest(groups):
                return max((2 * len(terms & group) / max(1, len(terms) + len(group))
                            for group in groups), default=0)
            return closest(words["more"]) - closest(words["less"])

        pool = [row for row in candidates if row["bvid"] not in skipped]
        return sorted(pool, key=affinity, reverse=True), examples
