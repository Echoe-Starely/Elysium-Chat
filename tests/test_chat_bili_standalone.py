"""Offline checks for standalone Bilibili jobs and old reading checkpoints."""

from datetime import datetime
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

FILES = Path(__file__).resolve().parents[1] / "platform/openwrt/package/elysiumd/files"
sys.path.insert(0, str(FILES))
from chat_bili_fish import BEIJING, BiliFish, FishStore, day_at
from chat_bili_fish_model import FishError
from chat_fish_persona import DEFAULT_FISH_PROFILE, SHARED_QUESTION, friend_question
from chat_fish_relay import compose
from chat_owner import contact_guide


UID = "42"
VIDEO = "BV0000000100"
MODEL = {"baseUrl": "http://127.0.0.1:11434/v1", "model": "offline", "apiKey": ""}
NOW = int(datetime(2026, 1, 2, 10, 0, 30, tzinfo=BEIJING).timestamp())
COMPANION = dict(mode="shared", name="小禾", summary="喜欢植物。" * 1600, voice="慢慢说", boundaries="")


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

    def test_overview_uses_only_the_saved_fish_name_across_renames_and_restart(self):
        app = self.restart()
        self.assertEqual(app.overview(UID), {"fishName": DEFAULT_FISH_PROFILE["name"]})
        fish = dict(name=" 鲸鲸 ", description="独立设置", style="自然", boundaries="不公开隐私")
        app.operate(dict(op="persona", profile=fish))
        self.assertEqual(app.overview(UID), {"fishName": "鲸鲸"})
        with patch.object(self.store, "write", side_effect=OSError), self.assertRaises(FishError):
            app.operate(dict(op="persona", profile=dict(fish, name="没保存")))
        with patch.object(app, "active_stage", return_value="read"):
            self.assertEqual(app.overview(UID), {"stage": "read", "fishName": "鲸鲸"})

        restarted = self.restart()
        with patch.object(self.store, "read", side_effect=OSError):
            self.assertEqual(restarted.overview(UID), {})
        self.assertEqual(restarted.overview(UID), {"fishName": "鲸鲸"})

    def test_only_the_original_factory_description_loses_the_fixed_friend_name(self):
        description = "也是爱莉的朋友。" + DEFAULT_FISH_PROFILE["description"]
        profile = dict(DEFAULT_FISH_PROFILE, name="鲸鲸", description=description)
        app = self.restart()
        self.assertEqual(app.operate(dict(op="persona", profile=profile))["profile"], profile)
        self.assertEqual(app.operate(dict(op="persona"))["profile"], dict(DEFAULT_FISH_PROFILE, name="鲸鲸"))
        profile["description"] += "爱莉和大肥鱼是我的朋友。"
        self.assertEqual(app.operate(dict(op="persona", profile=profile))["profile"], profile)

    async def test_dialogue_uses_saved_names_without_rewriting_the_diary_or_sharing_the_private_text(self):
        app = self.restart()
        app.operate(dict(op="persona", profile=dict(DEFAULT_FISH_PROFILE, name="鲸鲸")))
        app.operate(dict(op="diaryclock", time="09:00"))
        app.operate(dict(op="run", uid=UID, requestId="a"*32, model=MODEL))
        await app.active[1]
        passage = dict(text="A tree.", refs=[dict(id=0, evidenceIndex=0)])
        self.model.side_effect = [dict(summary=passage, publicDiary=passage, reply=passage),
                                  dict(privateDiary=passage)]
        job = dict(op="diaryrun", uid=UID, requestId="b"*32, model=MODEL)
        for bad in ["", " a", "x\ny", "长"*81, None, {}]:
            with self.assertRaises(ValueError):
                app.operate(dict(job, questioner=bad))
        with self.assertRaises(ValueError):
            app.operate(dict(job, questioner="小葵", companion=COMPANION))
        app.operate(dict(job, questioner="小葵"))
        await app.active[1]
        _, prompt, material = self.model.await_args_list[2].args
        self.assertEqual(material["questioner"], "小葵")
        self.assertEqual(material["question"], "鲸鲸，今天在 B 站看到了什么？挑一件你最想和我聊的事吧。")
        self.assertIn("鲸鲸", prompt)
        self.assertNotIn("爱莉", str(self.model.await_args_list))
        self.assertNotIn("大肥鱼", str(self.model.await_args_list))
        self.assertNotIn("小葵", str(self.model.await_args_list[3]))
        old = app.public_today({"op":"today"})
        self.assertEqual(old["question"], material["question"])
        self.assertNotIn("questioner", old)
        app.operate(dict(op="persona", profile=dict(DEFAULT_FISH_PROFILE, name="小蓝")))
        for current in [app, self.restart()]:
            public = current.public_today({"op":"today"})
            self.assertEqual(public, dict(old, question=friend_question("小蓝")))
            diary = current.operate(dict(op="diary", uid=UID))
            self.assertEqual(diary["question"], public["question"])
            self.assertEqual(diary["reply"]["text"], "A tree.")
        generate = AsyncMock(return_value={"text":"朋友说树长新叶了。"})
        await compose(dict(persona=dict(COMPANION, mode="separate", name="小葵"), model=MODEL,
                           question=public["question"], answer=public["reply"]["text"]), generate)
        self.assertIn("小葵", generate.await_args.args[1])
        self.assertEqual(generate.await_args.args[2]["question"], friend_question("小蓝"))

    async def test_same_partner_reads_writes_and_shares_after_restart_without_overwriting_fish(self):
        app = self.restart()
        fish = dict(name="蓝蓝", description="独立设置", style="自然", boundaries="不公开隐私")
        app.operate(dict(op="persona", profile=fish))
        app.operate(dict(op="settings", uid=UID, settings=dict(interests=["Nature"], exclude=[], thoughts=True)))
        app.operate(dict(op="diaryclock", time="09:00"))
        app.operate(dict(op="schedule", uid=UID, schedule=dict(enabled=True, dailyLimit=1,
                    windows=[dict(start="10:00", end="10:01", wakes=1)])))
        passage = dict(text="我看到一棵树。", refs=[dict(id=0, evidenceIndex=0)])
        self.model.side_effect = [{"picks":[0]}, dict(summary="A tree.", thought="PRIVATE", references=[0]),
                                  dict(summary=passage, publicDiary=passage, reply=passage),
                                  dict(privateDiary=dict(passage, text="PRIVATE"))]
        for _ in range(2):
            service = self.restart()
            due = service.operate(dict(op="due"))
            self.assertEqual(due["status"], "due")
            accepted = service.operate(dict(op="tick", uid=UID, requestId=due["requestId"],
                                            model=MODEL, companion=COMPANION))
            self.assertEqual(accepted["status"], "started")
            await service.active[1]
        self.assertEqual(self.model.await_count, 4)
        for call in self.model.await_args_list:
            model, prompt, material = call.args[:3]
            self.assertIn(COMPANION["summary"], prompt)
            self.assertIn("小禾", prompt)
            self.assertNotIn("爱莉", prompt)
            self.assertNotIn("蓝蓝", prompt)
            if "sources" in material:
                self.assertEqual(material["question"], SHARED_QUESTION)
                self.assertNotIn("PRIVATE", str(material))
        reopened = self.restart()
        day = reopened.public_today({"op":"today"})
        self.assertEqual(day["companion"], "小禾")
        self.assertEqual(day["reply"]["refs"], [VIDEO])
        self.assertNotIn("PRIVATE", str(day))
        self.assertEqual(reopened.operate(dict(op="persona"))["profile"], fish)
        self.assertEqual(reopened.operate(dict(op="diary", uid=UID))["companion"], "小禾")
        self.assertEqual(reopened.operate(dict(op="due"))["status"], "idle")

    async def test_mode_change_between_reading_and_diary_cannot_change_the_reader(self):
        app = self.restart()
        app.operate(dict(op="diaryclock", time="09:00"))
        app.operate(dict(op="run", uid=UID, requestId="e"*32, model=MODEL, companion=COMPANION))
        await app.active[1]
        app = self.restart()
        passage = dict(text="我看到一棵树。", refs=[dict(id=0, evidenceIndex=0)])
        self.model.side_effect = [dict(summary=passage, publicDiary=passage, reply=passage),
                                  dict(privateDiary=passage)]
        app.operate(dict(op="diaryrun", uid=UID, requestId="f"*32, model=MODEL))
        await app.active[1]
        day = app.public_today({"op":"today"})
        self.assertEqual(day["question"], SHARED_QUESTION)
        self.assertEqual(day["companion"], "小禾")

    async def test_shared_diary_after_switch_uses_only_the_new_readers_material(self):
        app = self.restart()
        app.operate(dict(op="diaryclock", time="09:00"))
        app.operate(dict(op="run", uid=UID, requestId="a"*32, model=MODEL))
        await app.active[1]
        app = self.restart()
        app.now = lambda: NOW + 60
        newer, scope = "BV0000000101", "d"*64
        self.read.return_value.update(bvid=newer, url=f"https://www.bilibili.com/video/{newer}/?p=1",
                                      title="Ocean", cues=[dict(at=1, end=2, text="A whale.")])
        passage = dict(text="A whale.", refs=[dict(id=0, evidenceIndex=0)])
        self.model.side_effect = [dict(summary="A whale.", thought="Blue.", references=[0]),
                                  dict(summary=passage, publicDiary=passage, reply=passage),
                                  dict(privateDiary=passage)]
        app.operate(dict(op="run", uid=UID, requestId="b"*32, model=MODEL, bvid=newer,
                         companion=COMPANION, readingScope=scope))
        await app.active[1]
        app.operate(dict(op="diaryrun", uid=UID, requestId="c"*32, model=MODEL, companion=COMPANION))
        await app.active[1]
        day = app.public_today({"op":"today"})
        self.assertEqual(day["count"], 2)
        self.assertEqual(day["readingScope"], scope)
        self.assertEqual(day["reply"]["refs"], [newer])
        self.assertNotIn("readingScope", app.operate(dict(op="diary", uid=UID)))
        for call in self.model.await_args_list[3:]:
            self.assertNotIn("Nature", str(call.args[2]))
            self.assertNotIn("Green.", str(call.args[2]))
        self.assertEqual([v["bvid"] for v in app.operate(dict(op="recall", scope=scope))["videos"]], [newer])

    async def test_switching_to_shared_before_writing_cannot_claim_the_other_readers_video(self):
        app = self.restart()
        app.operate(dict(op="diaryclock", time="09:00"))
        app.operate(dict(op="run", uid=UID, requestId="a"*32, model=MODEL))
        await app.active[1]
        passage = dict(text="A tree.", refs=[dict(id=0, evidenceIndex=0)])
        self.model.side_effect = [dict(summary=passage, publicDiary=passage, reply=passage),
                                  dict(privateDiary=passage)]
        app.operate(dict(op="diaryrun", uid=UID, requestId="b"*32, model=MODEL, companion=COMPANION))
        await app.active[1]
        day = app.public_today({"op":"today"})
        self.assertEqual(day["question"], friend_question(DEFAULT_FISH_PROFILE["name"]))
        self.assertNotIn("companion", day)
        self.assertEqual(day["reply"]["refs"], [VIDEO])
        self.assertNotIn("小禾", self.model.await_args_list[2].args[1])

    async def test_preview_and_owner_review_use_the_right_speaker(self):
        generate = AsyncMock(return_value={"text":"我今天看到树长新叶了。"})
        data = dict(persona=COMPANION, model=MODEL, question=SHARED_QUESTION, answer="树长新叶了。")
        await compose(data, generate)
        self.assertEqual(generate.await_args.args[2], {"reading":data["answer"]})
        self.assertIn("第一人称", generate.await_args.args[1])
        self.assertNotIn("大肥鱼", generate.await_args.args[1])
        self.assertIn("第一人称", contact_guide(True, True))
        self.assertNotIn("转述", contact_guide(True, False))
        with self.assertRaises(ValueError):
            await compose(dict(data, question=friend_question("鲸鲸")), generate)
        legacy = {k:v for k,v in COMPANION.items() if k != "mode"}
        await compose(dict(data, persona=legacy, question=friend_question("鲸鲸")), generate)
        self.assertIn("fishReply", generate.await_args.args[2])
        self.assertIn("不要说自己看了视频", generate.await_args.args[1])
        self.assertIn("转述", contact_guide(False, True))

    async def test_shared_search_and_same_day_recall_do_not_wait_for_the_diary(self):
        app = self.restart()
        app.operate(dict(op="settings", uid=UID, settings=dict(interests=["Nature", "科学"], exclude=["游戏"], thoughts=True)))
        scope = "a"*64
        self.discover.return_value["items"][0]["title"] = "黑洞"
        app.operate(dict(op="run", requestId="2"*32, uid=UID, model=MODEL, companion=COMPANION,
                         readingScope=scope, ownerTopics=["黑洞", "游戏解说"]))
        await app.active[1]
        self.assertEqual(self.discover.await_args.args[0], ["Nature", "黑洞"])
        pick, read = self.model.await_args_list
        self.assertEqual(pick.args[2]["ownerInterests"], ["黑洞"])
        self.assertEqual(pick.args[2]["interests"], ["Nature", "科学"])
        self.assertNotIn("ownerInterests", read.args[2])
        reopened = self.restart()
        reply = reopened.operate(dict(op="recall", scope=scope))
        self.assertEqual(reply, dict(date=day_at(NOW), videos=[
            dict(bvid=VIDEO,title="Nature",detail="A tree.",at=NOW)]))
        self.assertNotIn("Green.", str(reply))
        self.assertNotIn(scope, str(reopened.operate(dict(op="state"))))
        self.assertNotIn("黑洞", str(self.store.state(UID)))
        self.assertEqual(reopened.operate(dict(op="recall", scope="b"*64))["videos"], [])
        reopened.now = lambda: NOW+86400
        self.assertEqual(reopened.operate(dict(op="recall", scope=scope))["videos"], [])
        reopened.now = lambda: NOW
        reopened.account = lambda: "789"
        self.assertEqual(reopened.operate(dict(op="recall", scope=scope))["videos"], [])

    async def test_topics_are_ephemeral_and_never_apply_to_separate_or_fixed_readings(self):
        app = self.restart()
        request = dict(op="run", requestId="b"*32, uid=UID, model=MODEL)
        topics = dict(companion=COMPANION, readingScope="e"*64, ownerTopics=["黑洞"])
        for invalid in (dict(ownerTopics=["天文"]), dict(readingScope="a"*64),
                        dict(topics, bvid=VIDEO), dict(topics, ownerTopics=["https://test"]),
                        dict(topics, readingScope="bad"), dict(topics, ownerTopics=["天空"]*7)):
            with self.assertRaises(ValueError):
                app.operate(request | invalid)
        app.operate(request)
        await app.active[1]
        self.assertEqual(self.discover.await_args.args[0], [])
        self.assertNotIn("ownerInterests", self.model.await_args_list[0].args[2])
        self.assertEqual(app.operate(dict(op="recall",scope=topics["readingScope"]))["videos"], [])

    async def test_missing_evidence_cannot_become_a_memory(self):
        app = self.restart()
        self.read.return_value["cues"] = []
        app.frames = None
        app.operate(dict(op="run", uid=UID, requestId="b"*32, model=MODEL,
                         companion=COMPANION, readingScope="c"*64, ownerTopics=["天文"]))
        await app.active[1]
        self.assertEqual(self.discover.await_args.args[0], ["天文"])
        self.assertEqual(app.operate(dict(op="recall",scope="c"*64))["videos"], [])

    async def test_rotation_reserves_a_slot_for_each_and_preserves_feedback_settings(self):
        app = self.restart()
        prefs = dict(interests=["音乐", "自然"], exclude=["广告"], thoughts=True)
        app.operate(dict(op="settings", uid=UID, settings=prefs))
        self.model.side_effect = [{"picks":[]}, {"picks":[]}]
        for key in ("a", "b"):
            app = self.restart()
            app.operate(dict(op="run", requestId=key*32, uid=UID, model=MODEL,
                             companion=COMPANION, readingScope="d"*64, ownerTopics=["天文", "海洋"]))
            await app.active[1]
        self.assertEqual([c.args[0] for c in self.discover.await_args_list], [["音乐", "天文"], ["自然", "海洋"]])
        self.assertEqual(app.operate(dict(op="state"))["settings"], prefs)
        self.assertIn("优先挑主号", self.model.await_args_list[0].args[1])
        self.assertIn("优先追踪你自己", self.model.await_args_list[1].args[1])

    async def test_invalid_companion_cannot_start_or_overwrite_a_task(self):
        app = self.restart()
        for value in [None, dict(COMPANION, mode="separate"), dict(COMPANION, name="a\nb"),
                      dict(COMPANION, summary="字"*8001), dict(COMPANION, contacts={})]:
            with self.assertRaises(ValueError):
                app.operate(dict(op="run", uid=UID, requestId="a"*32, model=MODEL, companion=value))
        with self.assertRaises(ValueError):
            app.operate(dict(op="persona", companion=COMPANION))
        self.assertEqual(app.operate(dict(op="state"))["quota"]["used"], 0)
        self.model.assert_not_called()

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

    async def test_pending_job_is_not_transferred_to_a_new_owner_or_reader(self):
        for other in ({}, dict(companion=COMPANION, readingScope="c"*64),
                      dict(companion=dict(COMPANION, name="小蓝"), readingScope="a"*64)):
            saved = self.store.state(UID)
            saved["timing"].update(date=day_at(NOW), used=1, lastAt=NOW-1)
            saved["job"].update(trigger="manual", status="running", stage="select", requestId="2"*32)
            saved["resume"] = dict(request="2"*32, started=NOW-1, requested=None, resumes=0, retryAt=0,
                                   recall=False, phase="ordinary", memory=None, offered=None, queue=[VIDEO],
                                   tried=[], current=None, observed=None, reader="小禾", readingScope="a"*64)
            self.store.put(UID, "state", saved)
            service = self.restart()
            result = service.operate(dict(op="run", uid=UID, requestId="2"*32, model=MODEL, **other))
            self.assertEqual(result["job"]["status"], "interrupted")
            self.assertNotIn("resume", self.store.state(UID))
            self.assertEqual(result["quota"]["used"], 1)
            self.assertIsNone(service.active)
        self.read.assert_not_awaited()
        self.model.assert_not_awaited()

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
