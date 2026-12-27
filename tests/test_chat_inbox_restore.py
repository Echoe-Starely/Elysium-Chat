"""Exercise the native QQ worker offline with a local inbox and synthetic events."""

import asyncio
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "platform/openwrt/package/elysiumd/files"))
from worker import History, Worker, owner


class Bot:
    def __init__(self):
        self.account = 123
        self.writer = object()
        self.messages = []
        self.on_identity = None

    async def call(self, action, params=None):
        if action == "get_login_info":
            if self.on_identity:
                self.on_identity()
            return {"user_id": self.account}
        if action == "get_friend_list":
            return [{"user_id": 456}, {"user_id": 789}]
        if action == "get_group_list":
            return [{"group_id": 321}, {"group_id": 987}]
        if action == "get_friend_msg_history":
            assert params["user_id"] == "456"
            return {"messages": self.messages}
        raise AssertionError(action)


def message(ident, **extra):
    return dict({"self_id": 123, "user_id": 456, "post_type": "message", "message_type": "private",
                 "message_id": ident, "message": "test", "time": int(time.time())}, **extra)


class InboxRestore(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / "history.db"
        self.contacts = {"accountId": "123", "friends": "456", "groups": "321"}
        self.bot = Bot()
        await self.start()

    async def start(self):
        history = History(self.path)
        self.addCleanup(history.db.close)
        self.worker = Worker(history, self.bot, None)
        await self.worker.sync()

    async def restore(self):
        return await self.worker.action("restore-contacts", {"contacts": self.contacts})

    def inbox(self):
        rows = self.worker.history.db.execute("SELECT kind, target, id, direction FROM messages ORDER BY rowid")
        return [tuple(row) for row in rows]

    def shared(self):
        self.worker.permissions(self.contacts)
        self.worker.config = dict(persona=dict(name="小禾", mode="shared"),
            rules=dict(memory=True, privateReplies=True,
                       behavior=dict(closeFriendAccountId="123", closeFriendQq="456", longTermMemory=True)))
        owner.configure(self.worker.history.db, "123", self.worker.config["rules"])
        self.worker.history.collect_owner = True
        return dict(accountId="123", targetId="456", name="小禾")

    async def test_only_owner_preferences_are_used_and_edits_take_effect(self):
        peer = self.shared()
        db = self.worker.history.db
        now = int(time.time())
        texts = ["我最近特别喜欢天文和黑洞。", "我喜欢看猫咪的视频！", "我现在不喜欢黑洞了",
                 "朋友说，我喜欢火车", "要是我喜欢摄影呢？", "我喜欢你", "我喜欢账号123456",
                 "我喜欢的密码是abc", "我喜欢https://example.org", "我喜欢星空吗？",
                 "我对海洋很感兴趣", "我喜欢看天文"]
        for n, text in enumerate(texts):
            owner.record(db, "123", "456", str(n), "incoming", now, text, "")
        owner.record(db, "123", "456", "90", "outgoing", now, "我喜欢园艺", "")
        owner.record(db, "123", "456", "91", "incoming", now+10000, "我喜欢模型", "")
        self.assertEqual(await self.worker.action("reading-topics", peer), ["天文", "海洋", "猫咪"])
        for replacement in [dict(accountId="789"), dict(targetId="789"), dict(name="旧伙伴")]:
            self.assertEqual(await self.worker.action("reading-topics", peer | replacement), [])
        for op in ("correct", "forget"):
            row = db.execute("SELECT * FROM owner_messages WHERE id='1'").fetchone()
            owner.manage(db, "123", "456", dict(op=op, seq=row["seq"], version=owner.archive.version(row),
                                               text="我喜欢画画"))
            expected = ["天文", "海洋"] + (["画画"] if op == "correct" else [])
            self.assertEqual(await self.worker.action("reading-topics", peer), expected)
        self.worker.config["persona"]["mode"] = "separate"
        self.assertEqual(await self.worker.action("reading-topics", peer), [])
        self.worker.config["persona"]["mode"] = "shared"
        self.worker.config["rules"]["memory"] = False
        self.assertEqual(await self.worker.action("reading-topics", peer), [])
        self.worker.config["rules"]["memory"] = True
        self.worker.allowed.clear()
        self.assertEqual(await self.worker.action("reading-topics", peer), [])

    async def test_old_interests_survive_unrelated_chatter_only_in_the_retained_archive(self):
        peer = self.shared()
        now = int(time.time())
        db = self.worker.history.db
        owner.record(db, "123", "456", "old", "incoming", now, "我喜欢天文和黑洞。", "")
        for i in range(owner.MAX_MESSAGES):
            owner.record(db, "123", "456", str(i), "incoming", now, "普通消息", "")
        self.assertCountEqual(await self.worker.action("reading-topics", peer), ["天文", "黑洞"])
        owner.record(db, "123", "456", "new", "incoming", now, "我对黑洞不感兴趣了。", "")
        self.assertEqual(await self.worker.action("reading-topics", peer), ["天文"])
        for i in range(owner.MAX_MESSAGES):
            owner.record(db, "123", "456", "later"+str(i), "incoming", now, "普通消息", "")
        self.assertEqual(await self.worker.action("reading-topics", peer), ["天文"])
        owner.forget(db, "123", "456")
        self.assertEqual(await self.worker.action("reading-topics", peer), [])

    async def test_private_names_and_addresses_are_not_search_terms(self):
        peer = self.shared()
        now = int(time.time())
        for i, text in enumerate(["我喜欢天文", "我喜欢王小明", "我喜欢沿河路十八号", "我喜欢工号A132",
                                  "我喜欢看工号A132的视频", "我喜欢《星际穿越》", "我喜欢看榫卯工艺的视频",
                                  "我喜欢摄影", "我不喜欢摄影了，以后不要再给我推荐"]):
            owner.record(self.worker.history.db, "123", "456", str(i), "incoming", now, text, "")
        self.assertEqual(await self.worker.action("reading-topics", peer), ["榫卯工艺", "星际穿越", "天文"])

    async def test_live_recall_only_for_current_owner_pending_request_and_date(self):
        import datetime
        peer = self.shared()
        now = int(time.time())
        date = datetime.datetime.fromtimestamp(now, datetime.timezone(datetime.timedelta(hours=8))).date()
        row = dict(bvid="BV0000000001", title="黑洞", detail="光线弯曲", at=now)
        data = dict(date=str(date), videos=[row, dict(row, at=now-86400), dict(row, at=now+86400)])
        self.assertIsNone(await self.worker.today_reading("123", "789"))
        task = asyncio.create_task(self.worker.today_reading("123", "456"))
        ticket = await asyncio.wait_for(self.worker.action("reading-wait", {}), 1)
        self.assertEqual(ticket["owner"], peer)
        await self.worker.action("reading-result", dict(token="expired", reading=data))
        self.assertFalse(task.done())
        await self.worker.action("reading-result", dict(token=ticket["token"], reading=data))
        result = await task
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["latest"][0]["detail"], "光线弯曲")
        task = asyncio.create_task(self.worker.today_reading("123", "456"))
        await asyncio.wait_for(self.worker.action("reading-wait", {}), 1)
        self.worker.reset_replies()
        self.assertIsNone(await task)
        self.assertIsNone(await self.worker.today_reading("123", "456"))

    async def test_paused_restart_keeps_history_and_records_only_authorized_messages(self):
        self.worker.permissions(self.contacts)
        self.worker.pause()
        self.worker.event(message(1))
        self.worker.history.db.close()
        await self.start()
        self.assertNotIn("contactsReady", await self.worker.action("reply-status", {}))
        cold = await self.worker.action("reply-status", {"includeContactsReady": True})
        self.assertFalse(cold["contactsReady"])
        status = await self.restore()
        self.assertTrue(status["contactsReady"])
        self.assertFalse(status["enabled"] or status["restoreEligible"])
        revision = self.worker.revision
        self.assertEqual(await self.restore(), status)
        self.assertEqual(self.worker.revision, revision)
        self.worker.event(message(2))
        self.worker.event(message(3, message_type="group", group_id=321))
        self.worker.event(message(4, user_id=789))
        self.worker.event(message(5, message_type="group", group_id=987))
        self.worker.event(message(6, self_id=888))
        self.bot.messages = [message(2), message(7), message(8, self_id=888)]
        await self.worker.reconcile_private("456")
        await self.worker.reconcile_private("456")
        self.assertEqual(self.inbox(), [
            ("private", "456", "1", "incoming"), ("private", "456", "2", "incoming"),
            ("group", "321", "3", "incoming"), ("private", "456", "7", "incoming")])
        self.assertTrue(self.worker.queue.empty())
        self.assertIsNone(self.worker.config)
        self.assertFalse(self.worker.history.collect_owner)

    async def test_restore_cannot_renew_expired_or_revoked_grants(self):
        self.worker.permissions(self.contacts)
        self.worker.social.departed("123", {("private", "456")})
        self.worker.history.db.close()
        await self.start()
        await self.restore()
        self.worker.event(message(1))
        self.assertFalse(self.worker.authorized("private", "456"))
        self.assertTrue(self.worker.authorized("group", "321"))
        self.worker.permissions(dict(self.contacts, groups=""))
        await self.restore()
        self.worker.event(message(2, message_type="group", group_id=321))
        self.assertFalse(self.worker.authorized("group", "321"))
        self.assertEqual(self.inbox(), [])

    async def test_first_events_wait_for_both_roster_and_grants_without_replying(self):
        self.worker.live_event(message(1))
        self.worker.live_event(message(1))
        self.worker.live_event(message(2, message_type="group", group_id=321))
        self.worker.live_event(message(3, user_id=789))
        self.worker.live_event(message(4, self_id=888))
        self.assertEqual(self.inbox(), [])
        await self.restore()
        self.assertEqual(self.inbox(), [("private", "456", "1", "incoming"), ("group", "321", "2", "incoming")])
        self.assertIsNone(self.worker.inbox_pending)
        self.assertIsNone(self.worker.inbox_timeout)
        self.worker.disconnect()
        self.worker.live_event(message(5))
        self.worker.permissions(self.contacts, restore=True)
        self.assertEqual(len(self.inbox()), 2)
        await self.worker.sync()
        self.assertEqual(self.inbox()[-1], ("private", "456", "5", "incoming"))
        self.assertTrue(self.worker.queue.empty())

    async def test_pending_events_are_bounded_and_cannot_cross_a_new_grant_or_session(self):
        for i in range(140):
            self.worker.live_event(message(i))
        self.assertEqual(len(self.worker.inbox_pending), 128)
        self.worker.disconnect()
        await self.worker.sync()
        self.worker.live_event(message(141))
        self.worker.permissions(self.contacts)
        self.assertEqual(self.inbox(), [])
        self.worker.disconnect()
        self.worker.live_event(message(142))
        self.worker.finish_inbox_startup()
        await self.worker.sync()
        self.assertEqual(self.inbox(), [])

    async def test_restore_rechecks_identity_and_does_not_race_a_permissions_change(self):
        self.bot.account = 888
        self.assertFalse((await self.restore())["contactsReady"])
        await self.worker.sync()
        self.assertFalse((await self.restore())["contactsReady"])
        self.assertFalse(self.worker.allowed)
        self.bot.account = 123
        await self.worker.sync()
        self.bot.on_identity = lambda: self.worker.permissions(dict(self.contacts, friends="", groups=""))
        await self.restore()
        self.assertFalse(self.worker.allowed)
        self.worker.disconnect()
        self.assertFalse((await self.restore())["contactsReady"])
