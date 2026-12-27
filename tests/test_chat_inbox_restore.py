"""Exercise the native QQ worker offline with a local inbox and synthetic events."""

import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "platform/openwrt/package/elysiumd/files"))
from worker import History, Worker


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
