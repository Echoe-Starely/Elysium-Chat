"""Exercise the local draft lifecycle, without a platform writer or remote model."""
import asyncio
from itertools import product
import json
from pathlib import Path
import sys
import tempfile
import unittest

FILES = Path(__file__).resolve().parents[1] / "platform/openwrt/package/elysiumd/files"
sys.path.insert(0, str(FILES))
import chat_bili_fish_actions as actions
from chat_bili_fish import BiliFish, FishStore, FRAME_READER_VERSION, SELECTION, SUMMARY
from chat_bili_fish_model import FishError


UID = "42"
BV = "BV0123456789"
MODEL = {"baseUrl": "https://example.com/v1", "model": "reading", "apiKey": "private-test-key"}
ENABLED = dict.fromkeys(actions.KINDS, True) | {"ownerUid": "12345", "ownerName": "本地主号"}


class PreviewTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = FishStore(Path(temp.name), lambda path, _limit: path.read_bytes(),
                               lambda path, data: path.write_bytes(data))
        self.uid = UID
        self.calls = []
        self.platform_reads = 0
        self.fail = None
        self.wait = None
        self.fish = self.restarted()

    def restarted(self):
        reader = BiliFish(self.store, lambda: self.uid, self.discover, self.material, self.verify,
                          model_call=self.model, now=lambda: 100000)
        reader.diary.pending = lambda *_: False
        return reader

    async def verify(self, uid):
        return self.uid == uid

    async def discover(self, interests, request):
        return {"status": "read", "uid": UID, "items": [{"bvid": BV, "title": "标题", "author": "作者"}]}

    async def material(self, request):
        self.platform_reads += 1
        return {"status": "material", "uid": self.uid, "bvid": BV, "page": 1, "cid": "51", "title": "标题",
                "url": f"https://www.bilibili.com/video/{BV}/?p=1",
                "cues": [{"at": 1, "end": 2, "text": "第一段物料"}, {"at": 3, "end": 4, "text": "第二段物料"}]}

    async def model(self, config, instruction, data):
        self.calls.append((instruction, data))
        if instruction == SELECTION:
            return {"picks": [0]}
        if instruction == SUMMARY:
            return {"summary": "事实摘要", "thought": "绝对私密想法", "references": [0, 1]}
        self.assertEqual(instruction, actions.INSTRUCTION)
        if self.wait:
            self.wait[0].set()
            await self.wait[1].wait()
        if self.fail:
            return self.fail
        return {"drafts": [{"kind": kind, "text": "这一处值得讨论", "refs": [0]}
                           for kind in data["kinds"] if kind != "share"],
                "skippedDrafts": [{"kind": "share", "text": "缺少值得分享的依据", "refs": []}]
                                  if "share" in data["kinds"] else []}

    def command(self, op, number, **more):
        return {"op": op, "uid": UID, "requestId": f"{number:032x}", "model": MODEL, **more}

    def configure(self, config=ENABLED):
        return self.fish.operate({"op": "actions", "uid": UID, "actions": config})

    def view(self):
        return self.fish.operate({"op": "state"})

    async def finish(self, command):
        self.fish.operate(command)
        if self.fish.active:
            await self.fish.active[1]
        return self.view()

    async def test_enabled_kinds_generate_after_read_and_skip_is_a_durable_decision(self):
        self.assertEqual(self.view()["actions"], actions.DEFAULT_ACTIONS)
        self.configure()
        self.fish.operate({"op": "settings", "uid": UID, "settings": {
            "thoughts": True, "interests": ["绝对私密兴趣"], "exclude": ["不合口味"]}})
        state = await self.finish(self.command("run", 1))
        self.assertEqual(state["job"]["status"], "done")
        self.assertEqual(state["quota"]["used"], 1)
        row = state["records"][0]
        self.assertEqual([r["kind"] for r in row["drafts"]], ["comment", "mention"])
        self.assertEqual(row["drafts"][1]["ownerUid"], ENABLED["ownerUid"])
        self.assertEqual(row["drafts"][0]["ownerName"], "")
        self.assertEqual(row["skippedDrafts"][0]["refs"], [])
        self.assertEqual(row["thought"], "绝对私密想法")
        model_input = json.dumps(self.calls[-1][1], ensure_ascii=False)
        for secret in ("绝对私密", "不合口味", "标题", "作者", "事实摘要", "本地主号", "12345", MODEL["apiKey"], BV):
            self.assertNotIn(secret, model_input)
        calls = len(self.calls)
        self.fish = self.restarted()
        for number in [2, 2, 3]:
            after = await self.finish(self.command("draft", number, bvid=BV))
            self.assertEqual(after, state)
        self.assertEqual(len(self.calls), calls)
        self.assertEqual(self.platform_reads, 1)

    async def test_backfill_only_missing_and_refresh_only_mention_when_owner_changes(self):
        first = await self.finish(self.command("run", 1))
        self.assertNotIn("drafts", first["records"][0])
        command = self.command("draft", 2, bvid=BV)
        with self.assertRaisesRegex(FishError, "bili_draft_disabled"):
            self.fish.operate(command)
        self.configure({**ENABLED, "share": False, "mention": False})
        self.assertEqual((await self.finish(command))["job"]["trigger"], "preview")
        self.configure({**ENABLED, "ownerUid": "", "ownerName": ""})
        state = await self.finish(self.command("draft", 3, bvid=BV))
        self.assertEqual(self.calls[-1][1]["kinds"], ["share", "mention"])
        self.assertEqual(state["records"][0]["drafts"][-1]["ownerUid"], "")
        changed = self.configure()
        self.assertEqual([r["kind"] for r in changed["records"][0]["drafts"]], ["comment"])
        # The old request remains a receipt even though the owner has changed.
        self.assertEqual(await self.finish(self.command("draft", 3, bvid=BV)), changed)
        after = await self.finish(self.command("draft", 4, bvid=BV))
        self.assertEqual(self.calls[-1][1]["kinds"], ["mention"])
        self.assertEqual(after["quota"], first["quota"])
        self.assertEqual(self.platform_reads, 1)
        self.uid = "51"
        self.assertFalse(self.view()["records"])
        self.assertEqual(self.view()["actions"], actions.DEFAULT_ACTIONS)
        with self.assertRaisesRegex(FishError, "bili_uid_mismatch"):
            self.fish.operate(command)

    async def test_deleting_target_while_model_runs_cannot_save_or_retarget_its_mention(self):
        await self.finish(self.command("run", 1))
        self.configure()
        self.wait = (asyncio.Event(), asyncio.Event())
        command = self.command("draft", 2, bvid=BV)
        self.fish.operate(command)
        await self.wait[0].wait()
        pending = self.fish.operate(command)
        self.assertEqual((pending["job"]["stage"], pending["job"]["trigger"]), ("draft", "preview"))
        with self.assertRaisesRegex(FishError, "bili_fish_busy"):
            self.fish.operate(self.command("draft", 3, bvid=BV))
        self.configure({**ENABLED, "comment": False, "ownerUid": "88", "ownerName": "另一主号"})
        self.wait[1].set()
        await self.fish.active[1]
        row = self.view()["records"][0]
        self.assertNotIn("drafts", row)
        self.assertEqual(row["skippedDrafts"][0]["kind"], "share")
        await self.finish(self.command("draft", 3, bvid=BV))
        self.assertEqual(self.view()["records"][0]["drafts"][0]["ownerUid"], "88")

    async def test_bad_model_data_preserves_diary_quota_and_supports_explicit_retry(self):
        self.configure()
        self.fail = {"drafts": [{"kind": "comment", "text": "bad", "refs": [99]}], "skippedDrafts": []}
        state = await self.finish(self.command("run", 1))
        self.assertEqual((state["job"]["status"], state["job"]["error"]), ("done", ""))
        self.assertEqual(state["job"]["reading"]["failures"],[{"step":"draft","attempt":1,"error":"model_response"}])
        self.assertEqual(self.store.get(UID,"last-draft")["calls"], 2)
        row = state["records"][0]
        self.assertEqual(row["summary"], "事实摘要")
        self.assertNotIn("drafts", row)
        before = len(self.calls)
        self.assertEqual(await self.finish(self.command("run", 1)), state)
        self.assertEqual(len(self.calls), before)
        self.fail = None
        done = await self.finish(self.command("draft", 2, bvid=BV))
        self.assertEqual(done["job"]["status"], "done")
        self.assertEqual(self.platform_reads, 1)
        self.assertEqual(state["quota"], done["quota"])

    async def test_visual_uses_verifiable_citations_only_and_rejects_old_or_empty_evidence(self):
        state = self.store.state(UID)
        row = {"bvid": BV, "page": 1, "cid": "51", "url": f"https://www.bilibili.com/video/{BV}/?p=1",
               "title": "标题", "createdAt": 10000, "status": "no_evidence",
               "summary": "", "thought": "", "evidence": []}
        self.store.record(state, row)
        self.configure()
        command = self.command("draft", 1, bvid=BV)
        for status in ("no_evidence", "visual_summary", "current"):
            if status != "no_evidence":
                state = self.store.state(UID)
                row.update(status="visual_summary", summary="可确认画面", frames=[
                    {"at": 6.2, "description": "蓝色讲台", "sha256": "a" * 64}])
                if status == "current":
                    row["frameReaderVersion"] = FRAME_READER_VERSION
                self.store.record(state, row)
            if status != "current":
                with self.assertRaisesRegex(FishError, "bili_draft_record"):
                    self.fish.operate(command)
            else:
                await self.finish(command)
        self.assertEqual(self.calls[-1][1]["sources"], [{"id": 0, "at": 6.2, "text": "蓝色讲台"}])
        self.assertEqual(self.calls[-1][1]["sourceType"], "frame")
        self.assertEqual(self.view()["quota"]["used"], 0)
        self.assertEqual(self.platform_reads, 0)

    async def test_malformed_settings_results_and_storage_are_rejected(self):
        config = actions.DEFAULT_ACTIONS
        for extra in ({"comment": 1}, {"ownerUid": "6"}, {"ownerName": "owner"}, {"live": True}, {"ownerUid": "-6",
                      "ownerName": "owner"}, {"ownerUid": "6", "ownerName": "x\ny"}):
            with self.assertRaises(ValueError):
                self.configure({**config, **extra})
        self.configure()
        await self.finish(self.command("run", 1))
        row = self.view()["records"][0]
        valid = {"kind": "comment", "text": "ok", "refs": [0]}
        for item in ({**valid, "text": MODEL["apiKey"]}, {**valid, "refs": [True]}, {**valid, "refs": [0, 0]},
                     {**valid, "ownerUid": "77"}, {**valid, "text": ""}):
            self.fail = {"drafts": [item], "skippedDrafts": []}
            with self.assertRaisesRegex(FishError, "model_response"):
                await actions.prepare(self.model, MODEL, row, ["comment"], ENABLED)
        self.fail = {"drafts": [valid], "skippedDrafts": [valid]}
        with self.assertRaisesRegex(FishError, "model_response"):
            await actions.prepare(self.model, MODEL, row, ["comment"], ENABLED)
        disk = self.store.state(UID)
        disk["records"][0]["drafts"][0]["ownerUid"] = "5"
        self.store.put(UID, "state", disk)
        with self.assertRaisesRegex(FishError, "bili_storage"):
            self.view()

    async def test_logout_during_preview_leaves_no_draft_and_no_shared_state(self):
        await self.finish(self.command("run", 1))
        self.configure()
        self.wait = (asyncio.Event(), asyncio.Event())
        self.fish.operate(self.command("draft", 2, bvid=BV))
        await self.wait[0].wait()
        self.uid = "66"
        self.wait[1].set()
        await self.fish.active[1]
        self.assertEqual(self.view()["records"], [])
        self.uid = UID
        old = self.view()
        self.assertEqual(old["job"]["error"], "bili_uid_mismatch")
        self.assertNotIn("drafts", old["records"][0])
        self.assertEqual(self.platform_reads, 1)

    async def test_eight_independent_switch_combinations_include_share_or_mention_alone(self):
        before = await self.finish(self.command("run", 1))
        original = self.store.state(UID)
        for number, flags in enumerate(product((False, True), repeat=3), 2):
            with self.subTest(flags=flags):
                self.store.put(UID, "state", original)
                self.configure({**actions.DEFAULT_ACTIONS, **dict(zip(actions.KINDS, flags))})
                enabled = [kind for kind, on in zip(actions.KINDS, flags) if on]
                self.fail = {"skippedDrafts": [], "drafts": [
                    {"kind": kind, "text": "这一处值得讨论。", "refs": [0]} for kind in enabled]}
                calls = len(self.calls)
                command = self.command("draft", number, bvid=BV)
                if not enabled:
                    with self.assertRaisesRegex(FishError, "bili_draft_disabled"):
                        self.fish.operate(command)
                    self.assertEqual(len(self.calls), calls)
                    continue
                state = await self.finish(command)
                self.assertEqual(len(self.calls), calls + 1)
                self.assertEqual(self.calls[-1][1]["kinds"], enabled)
                drafts = state["records"][0]["drafts"]
                self.assertEqual([row["kind"] for row in drafts], enabled)
                self.assertTrue(all((row["ownerUid"], row["ownerName"]) == ("", "") for row in drafts))
                self.assertEqual(state["quota"], before["quota"])
                self.assertEqual(self.platform_reads, 1)

    def test_only_complete_long_subtitle_cues_mark_a_comment_for_repair(self):
        cue = "中美真正的差距是原创和模仿"
        def marked(source, comment, status="summarized"):
            return actions.copied_subtitle({"status": status, "evidence": [{"text": source}]}, comment)
        self.assertTrue(marked(cue, f"「{cue}」，这一点很值得想想。"))
        self.assertTrue(marked("“" + cue + "。”", cue))
        self.assertFalse(marked(cue, "原创和模仿之间，这个分界难画。"))
        self.assertFalse(marked("卷积神经网络", "卷积神经网络这块我也踩过坑。"))
        self.assertFalse(marked("先画草图。", "先画草图。画到一半才看见问题。"))
        self.assertFalse(marked("torch.nn.functional.scaled_dot_product_attention",
                                "我也试过 torch.nn.functional.scaled_dot_product_attention。"))
        self.assertFalse(marked(cue, cue, status="visual_summary"))
        english = "The editor keeps every accepted change in its history"
        self.assertTrue(marked(english + ".", "That phrase, " + english + ", sticks with me."))
        self.assertFalse(marked(english, "Keeping an edit history has saved me before."))

    async def test_explicit_legacy_repair_replaces_only_copied_comment_after_success(self):
        self.configure()
        await self.finish(self.command("run", 1))
        cue = "中美真正的差距是原创和模仿"
        saved = self.store.state(UID)
        row = saved["records"][0]
        row["evidence"][0]["text"] = cue
        row["drafts"][0]["text"] = f"“{cue}”，这句我赞同。"
        share = row.pop("skippedDrafts")[0] | {"text": "这个角度能帮人区分两种常混淆的判断。", "refs": [1]}
        row["drafts"].insert(1, share)
        self.store.put(UID, "state", saved)
        before = self.view()
        self.fish = self.restarted()
        self.assertEqual(self.view(), before)
        self.assertEqual(actions.missing(row, ENABLED), [])
        self.assertEqual(actions.missing(row, ENABLED, review_comment=True), ["comment"])

        # Keep the original until a replacement succeeds, including on an explicit abstention.
        template = {"kind": "comment", "text": "“" + cue + "”，是这样。", "refs": [0]}
        for number, output in [(2, {"drafts": [template], "skippedDrafts": []}),
                               (3, {"drafts": [], "skippedDrafts": [{**template, "text": "缺少新反应", "refs": []}]})]:
            self.fail = output
            command = self.command("draft", number, bvid=BV)
            failed = await self.finish(command)
            self.assertEqual(failed["job"]["error"], "model_response")
            self.assertEqual(failed["records"], before["records"])
            self.assertEqual(self.calls[-1][1]["kinds"], ["comment"])
            count = len(self.calls)
            self.assertEqual(await self.finish(command), failed)
            self.assertEqual(len(self.calls), count)

        self.fail = {"drafts": [{**template, "text": "这把尺子，我得再想想。"}], "skippedDrafts": []}
        self.wait = (asyncio.Event(), asyncio.Event())
        command = self.command("draft", 4, bvid=BV)
        self.fish.operate(command)
        await self.wait[0].wait()
        self.assertEqual(self.view()["records"], before["records"])
        self.wait[1].set()
        await self.fish.active[1]
        after = self.view()
        expected = json.loads(json.dumps(before["records"]))
        expected[0]["drafts"][0]["text"] = "这把尺子，我得再想想。"
        self.assertEqual(after["records"], expected)
        self.assertEqual(after["quota"], before["quota"])
        self.assertEqual(self.platform_reads, 1)
        self.assertEqual(self.calls[-1][1]["kinds"], ["comment"])
        count = len(self.calls)
        self.fish = self.restarted()
        self.assertEqual(await self.finish(self.command("draft", 5, bvid=BV)), after)
        self.assertEqual(len(self.calls), count)

    async def test_new_quoted_comment_cannot_discard_valid_sibling_drafts(self):
        self.configure()
        first = await self.finish(self.command("run", 1, bvid=BV))
        row = self.store.state(UID)
        source = row["records"][0]
        source.pop("drafts")
        source.pop("skippedDrafts")
        source["evidence"][1]["text"] = "只有完整记录第一次尝试的过程才会发现问题"
        self.store.put(UID, "state", row)
        self.fail = {"drafts": [
            {"kind": "comment", "text": "只有完整记录第一次尝试的过程才会发现问题，我同意。", "refs": [0]},
            {"kind": "share", "text": "这个案例适合对照第一次实验。", "refs": [0]},
            {"kind": "mention", "text": "你会把哪一步先记下来？", "refs": [1]}], "skippedDrafts": []}
        failed = await self.finish(self.command("draft", 2, bvid=BV))
        self.assertEqual(failed["job"]["error"], "model_response")
        self.assertEqual([r["kind"] for r in failed["records"][0]["drafts"]], ["share","mention"])
        self.fail = None
        await self.finish(self.command("draft", 3, bvid=BV))
        self.assertEqual(self.calls[-1][1]["kinds"], ["comment"])
        self.assertEqual(self.view()["quota"], first["quota"])

    async def test_explicit_targets_links_and_main_account_placeholder_never_escape_their_kind(self):
        await self.finish(self.command("run", 1))
        record = self.view()["records"][0]
        for group in actions.GROUPS:
            for kind in actions.KINDS:
                async def reply(text):
                    value = {"drafts": [], "skippedDrafts": []}
                    value[group] = [{"kind": kind, "text": text, "refs": [0]}]
                    async def model(*_):
                        return value
                    return await actions.prepare(model, MODEL, record, [kind], ENABLED)
                for text in ("快问@第三人", "请通知＠全体成员", "联系 mail@example.net",
                             "转发到 b23.tv/abc", "参看 example.photography/a", "详情 https://例子.中国/页",
                             "详见ｗｗｗ．例子．ｃｎ", "链接 192.0.2.1:8080/a", "跳转 //host:123/a",
                             "复制 foo。com/path", "点击 @[name]", "看一下 Node.js/docs",
                             "@主号 @第三人 好看", "联系＠\u200b某人"):
                    with self.subTest(group=group,kind=kind,text=text), self.assertRaisesRegex(FishError, "model_response"):
                        await reply(text)
                for normal in ("Node.js、ASP.NET 与 C++，Python 3.12 支持 4K@60Hz 和 1080p@120fps。",
                               "README.md 介绍了 torch.compile、systemd.service 和 npm install @vue/runtime-core。"):
                    self.assertEqual((await reply(normal))[group][0]["text"], normal)
                if kind == "mention" and group == "drafts":
                    entry = (await reply("@主号 这一处值得讨论。"))[group][0]
                    self.assertEqual((entry["text"], entry["ownerUid"]), ("这一处值得讨论。", ENABLED["ownerUid"]))
                else:
                    with self.assertRaisesRegex(FishError, "model_response"):
                        await reply("@主号 这一处值得讨论。")
