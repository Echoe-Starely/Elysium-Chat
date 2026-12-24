"""Offline checks for standalone Bilibili jobs and old reading checkpoints."""

from datetime import datetime
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock

FILES = Path(__file__).resolve().parents[1] / "platform/openwrt/package/elysiumd/files"
sys.path.insert(0, str(FILES))
from chat_bili_fish import BEIJING, BiliFish, FishStore, day_at


UID = "42"
VIDEO = "BV0000000100"
MODEL = {"baseUrl": "http://127.0.0.1:11434/v1", "model": "offline", "apiKey": ""}
NOW = int(datetime(2026, 1, 2, 10, 0, 30, tzinfo=BEIJING).timestamp())


class ReadingIsolation(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = FishStore(self.root, lambda path, limit: path.read_bytes(),
                               lambda path, data: path.write_bytes(data))
        self.store.put("shared", "reading-owner", UID)
        self.discover = AsyncMock(return_value={"status": "read", "uid": UID, "items": [
            {"bvid": VIDEO, "title": "Nature", "author": "Creator"}]})
        self.read = AsyncMock(return_value={
            "status": "material", "uid": UID, "bvid": VIDEO, "page": 1, "cid": "11",
            "url": f"https://www.bilibili.com/video/{VIDEO}/?p=1", "title": "Nature",
            "cues": [{"at": 1, "end": 2, "text": "A tree."}]})
        self.model = AsyncMock(side_effect=[{"picks": [0]},
            {"summary": "A tree.", "thought": "Green.", "references": [0]}])
        self.legacy = self.root / "unused.db"

    def restart(self):
        return BiliFish(self.store, lambda: UID, self.discover, self.read, AsyncMock(return_value=True),
                        frames=AsyncMock(), model_call=self.model, now=lambda: NOW, x_database=self.legacy)

    async def test_scheduled_read_after_restart_uses_only_this_account(self):
        app = self.restart()
        app.operate({"op": "settings", "uid": UID,
                     "settings": {"interests": ["Nature"], "exclude": [], "thoughts": True}})
        app.operate({"op": "schedule", "uid": UID, "schedule": {"enabled": True, "dailyLimit": 3,
                     "windows": [{"start": "10:00", "end": "10:01", "wakes": 1}]}})
        self.store.put("x", "state", {"unrelated": True})
        service = self.restart()
        due = service.operate({"op": "due"})
        self.assertEqual(due["status"], "due")
        result = service.operate({"op": "tick", "uid": UID, "requestId": due["requestId"], "model": MODEL})
        self.assertEqual(result["status"], "started")
        await service.active[1]
        reopened = self.restart()
        state = reopened.operate({"op": "state"})
        self.assertEqual(state["job"]["status"], "done", state["job"])
        self.assertEqual(state["quota"]["used"], 1)
        self.assertEqual([r["bvid"] for r in state["records"]], [VIDEO])
        self.assertEqual(reopened.operate({"op": "due"})["status"], "idle")
        self.assertEqual(self.store.get("x", "state"), {"unrelated": True})
        self.assertFalse(self.legacy.exists())

    async def test_legacy_pending_job_is_not_replayed_or_charged_twice(self):
        saved = self.store.state(UID)
        saved["timing"].update(date=day_at(NOW), used=2, lastAt=NOW-1,
                               lastPlatform="x", xImported=1, xDebit="1"*32)
        saved["job"].update(trigger="manual", status="running", stage="select", requestId="2"*32)
        saved["resume"] = dict(request="2"*32, started=NOW-1, requested=None, resumes=0, retryAt=0,
                               recall=True, phase="memory", memory={"question": "private"},
                               offered=None, queue=[VIDEO], tried=[], current=None, observed=None)
        self.store.put(UID, "state", saved)
        service = self.restart()
        self.assertEqual(service.operate({"op": "due"})["status"], "idle")
        status = service.operate({"op": "state"})
        self.assertEqual(status["quota"]["used"], 2)
        self.assertEqual(status["job"]["status"], "interrupted")
        self.assertNotIn("private", str(status))
        with self.assertRaises(ValueError):
            service.operate({"op": "run", "uid": UID, "requestId": "3"*32,
                             "model": MODEL, "recallQuestion": True})
        self.model.assert_not_awaited()
        self.read.assert_not_awaited()
        self.assertFalse(self.legacy.exists())
