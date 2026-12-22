"""Bilibili cross-day memory uses real FishStore JSON and fake providers only."""
import asyncio
import json
from pathlib import Path
import sys
import tempfile
import unittest

FILES = Path(__file__).resolve().parents[1] / "platform/openwrt/package/elysiumd/files"
sys.path.insert(0,str(FILES))
from chat_bili_fish import BiliFish, FishStore, DEFAULT_FISH_PROFILE
from chat_bili_fish_diary import day_at
from chat_bili_fish_model import ContextLimit, FishError, complete

UID = "42"
QUESTION = "我好奇植物灯的颜色会影响叶片吗？"
NOW = 1797080400


class FishMemory(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = FishStore(self.root, lambda path,limit:path.read_bytes(), lambda path,data:path.write_bytes(data))
        self.store.put("shared","reading-owner",UID)
        self.calls = []
        self.searches = []
        self.today = day_at(NOW)
        self.state = dict(uid=UID,settings=dict(thoughts=True,interests=["植物"],exclude=["广告"]),
                          records=[],job={"requestId":"test"},resume=dict(offered=None))
        self.fish = self.restart()

    def restart(self):
        return BiliFish(self.store,lambda:UID,self.discover,None,self.verify,model_call=self.model,now=lambda:NOW)

    async def verify(self,uid):
        self.assertEqual(uid,UID)
        return True

    async def discover(self,terms,request):
        self.searches.append(terms)
        return {"status":"read","uid":UID,"items":[
            {"bvid":"BV0000000100","title":"植物灯实测","author":"作者"},
            {"bvid":"BV0000000200","title":"植物广告","author":"商家"}]}

    async def model(self,model,prompt,material):
        self.calls.append(material)
        if "candidates" in material:
            return {"picks":[0]}
        if "privateSources" in material:
            return {"privateDiary":{"text":"今天留意了新叶。","refs":[{"id":0,"evidenceIndex":0}]}}
        return dict(summary=None,publicDiary=None,reply=None)

    def save(self,n,ago,thought):
        bvid = f"BV{n:010d}"
        self.fish.diary.remember(UID,dict(bvid=bvid,page=1,title="植物观察",createdAt=NOW-ago*86400,
            url=f"https://www.bilibili.com/video/{bvid}/?p=1",thought=thought,status="summarized",
            evidence=[{"text":"植物刚长了新叶。"}]))

    def observe(self,n,ago,thought,evidence="比较植物灯的颜色与叶片生长。"):
        bvid = f"BV{n:010d}"
        self.fish.diary.remember(UID,dict(bvid=bvid,page=1,title="植物灯的颜色",createdAt=NOW-ago*86400,
            url=f"https://www.bilibili.com/video/{bvid}/?p=1",thought=thought,status="summarized",
            evidence=[{"text":evidence}]))

    async def test_unrelated_conclusion_within_one_thought_preserves_open_question(self):
        self.observe(1,4,"我好奇植物灯省电吗？我终于弄清相机的颜色了。")
        self.observe(2,3,"我好奇相机的颜色如何？")
        self.observe(3,2,"终于弄清花瓶的颜色如何了。","画面上是花瓶的颜色如何改变。")
        self.observe(4,1,"我终于弄清植物灯有几种了。","植物灯有三种。")
        questions=self.fish.diary.prior_questions(self.state,self.today)
        self.assertEqual({q["bvid"] for q in questions},{"BV0000000001","BV0000000002"})
        self.assertTrue(all("laterEvidence" not in q for q in questions))

    async def test_daily_growth_cannot_be_invented_from_one_binge_or_unrelated_material(self):
        self.observe(1,3,"我喜欢蓝色植物灯。")
        self.observe(2,3,"我偏爱蓝色植物灯。")
        self.observe(3,2,"植物灯的造型很好看。","画面里是三只花盆。")
        self.observe(4,0,"植物灯亮了。")
        await self.fish._choose(self.state,{},DEFAULT_FISH_PROFILE)
        await self.fish.diary.generate(self.state,self.today,{"apiKey":""},self.model,self.verify)
        self.assertNotIn("readingGrowth",str(self.calls))

    async def test_private_diary_growth_drops_on_retry_and_cannot_survive_owner_change(self):
        for n in range(1,4):
            self.observe(n,3-n,"我喜欢植物灯。")
        async def model(config,prompt,material):
            self.calls.append(material)
            if "sources" in material:
                self.assertNotIn("readingGrowth",material)
                return dict(summary=None,publicDiary=None,reply=None)
            if len(self.calls)==2:
                self.assertIn("readingGrowth",material)
                raise ContextLimit(400)
            self.assertNotIn("readingGrowth",material)
            self.store.put("shared","reading-owner","43")
            return dict(privateDiary=dict(text="未授权",refs=[dict(id=0,evidenceIndex=0)]))
        await self.fish.diary.generate(self.state,self.today,{"apiKey":""},model,self.verify)
        self.assertEqual(len(self.calls),3)
        self.assertTrue(self.restart().diary.pending(UID,self.today,True))

    async def test_word_overlap_cannot_close_a_different_subject_or_a_different_question(self):
        self.observe(1,4,"我好奇植物灯的颜色会怎样？")
        self.observe(2,3,"我好奇植物灯真的省电吗？")
        self.observe(3,2,"终于弄清相机的颜色是白色。","相机的颜色是白色。")
        self.observe(4,1,"终于弄清植物灯的颜色偏暖。","这款植物灯的颜色偏暖。")
        self.observe(5,0,"终于弄清植物灯的颜色偏暖。","这款植物灯的颜色偏暖。")
        questions=self.fish.diary.prior_questions(self.state,day_at(NOW-86400))
        self.assertEqual(len(questions),2)
        self.assertTrue(all("laterEvidence" not in q for q in questions))
        unresolved,=self.restart().diary.prior_questions(self.state,self.today)
        self.assertEqual(unresolved["bvid"],"BV0000000002")
        self.assertNotIn("laterEvidence",unresolved)
        await self.fish.diary.generate(self.state,self.today,{"apiKey":""},self.model,self.verify)
        self.assertNotIn("questionSource",str(self.calls[-1]))
        self.observe(6,0,"终于弄清植物灯省电的原理了。","植物灯省电的原理是采用LED。")
        self.assertFalse(self.fish.diary.prior_questions(self.state,self.today,through=NOW))

    async def test_new_clues_require_both_subject_and_aspect_to_resolve(self):
        self.observe(1,5,"我好奇植物灯真的省电吗？")
        self.observe(2,4,"终于弄清植物灯省电的原理了。","植物灯的颜色很暖。")
        self.observe(3,3,"我想知道植物灯功耗是多少？","植物灯的功耗是六瓦。")
        self.observe(4,2,"终于弄清相机的用法。植物灯很省电。","植物灯确实很省电。")
        questions=self.fish.diary.prior_questions(self.state,self.today)
        self.assertEqual(len(questions),2)
        self.observe(5,1,"我终于弄清植物灯的耗电量了。","植物灯功耗是六瓦。")
        self.assertEqual(self.fish.diary.prior_questions(self.state,self.today),[])

    async def test_negative_stance_cannot_be_inferred_from_another_subject_or_a_quote(self):
        self.observe(1,4,"我不喜欢植物灯。")
        self.observe(2,3,"我讨厌植物灯。")
        await self.fish._choose(self.state,{},DEFAULT_FISH_PROFILE)
        self.assertEqual(self.calls[-1]["readingGrowth"][0]["stance"],"consistent_dislike")
        self.observe(3,2,"我不喜欢相机，植物灯还要再看看。")
        await self.fish._choose(self.state,{},DEFAULT_FISH_PROFILE)
        self.assertNotIn("stance",self.calls[-1]["readingGrowth"][0])

    async def test_stable_opinion_requires_two_days_of_explicit_consistent_statements(self):
        self.observe(1,4,"我喜欢植物灯。")
        self.observe(2,3,"我偏爱植物灯。")
        self.observe(3,0,"我对植物灯有新想法。")
        await self.fish._choose(self.state,{},DEFAULT_FISH_PROFILE)
        await self.fish.diary.generate(self.state,self.today,{"apiKey":""},self.model,self.verify)
        pick,public,private=self.calls
        for item in (pick,private):
            self.assertEqual(item["readingGrowth"][0]["stance"],"consistent_like")
        self.assertNotIn("readingGrowth",public)
        self.assertNotIn("consistent_like",str(self.store.get(UID,"last-selection")))

    async def test_balanced_opinions_are_scoped_to_subject_and_aspect_in_private_material(self):
        source = "植物灯的颜色和亮度实测。"
        self.observe(1,4,"我喜欢植物灯的颜色，亮度有点刺眼。",source)
        self.observe(2,3,"我喜欢植物灯的颜色，不过亮度还是太高。",source)
        self.observe(3,0,"我想再看看植物灯的颜色。",source)
        await self.fish._choose(self.state,{},DEFAULT_FISH_PROFILE)
        await self.fish.diary.generate(self.state,self.today,{"apiKey":""},self.model,self.verify)
        pick,public,private=self.calls
        for material in (pick,private):
            trail,=material["readingGrowth"]
            self.assertNotIn("stance",trail)
            self.assertEqual(trail["aspects"],{"颜色":"consistent_like","亮度":"consistent_dislike"})
            self.assertIn("刺眼",trail["history"][0]["thought"])
        self.assertNotIn("readingGrowth",public)
        self.assertNotIn("aspects",str(self.store.get(UID,"last-selection")))

    async def test_new_observation_can_reverse_one_aspect_without_overwriting_another(self):
        source="植物灯的颜色和亮度实测。"
        self.observe(1,5,"我喜欢植物灯的颜色，亮度太高。",source)
        self.observe(2,4,"我喜欢植物灯的颜色，但不喜欢亮度。",source)
        self.observe(3,3,"我不喜欢植物灯的色温，亮度还是太高。",source)
        await self.fish._choose(self.state,{},DEFAULT_FISH_PROFILE)
        trail=self.calls[-1]["readingGrowth"][0]
        self.assertNotIn("stance",trail)
        self.assertEqual(trail["aspects"],{"颜色":"changed","亮度":"consistent_dislike"})
        self.assertEqual(trail["history"][0]["bvid"],"BV0000000002")

    async def test_product_reservations_and_different_subjects_do_not_become_a_blanket_like(self):
        self.observe(1,5,"我喜欢植物灯，不过不太喜欢这款。")
        self.observe(2,4,"我喜欢植物灯，但这款我不想买。")
        await self.fish._choose(self.state,{},DEFAULT_FISH_PROFILE)
        self.assertNotIn("stance",self.calls[-1]["readingGrowth"][0])
        for i in (3,2):
            self.observe(10+i,i,"我喜欢植物灯的颜色，相机的亮度很刺眼。","植物灯的颜色和亮度。")
        await self.fish._choose(self.state,{},DEFAULT_FISH_PROFILE)
        trail=self.calls[-1]["readingGrowth"][0]
        self.assertNotIn("stance",trail)
        self.assertNotIn("亮度",trail.get("aspects",{}))
        self.observe(20,1,"我好像喜欢植物灯的颜色。")
        await self.fish._choose(self.state,{},DEFAULT_FISH_PROFILE)
        self.assertNotIn("aspects",self.calls[-1]["readingGrowth"][0])

    async def test_latest_pair_can_reverse_or_suspend_a_preference(self):
        self.observe(1,6,"我喜欢植物灯。")
        self.observe(2,3,"我喜欢植物灯。")
        self.observe(3,2,"我现在不喜欢植物灯了。")
        await self.fish._choose(self.state,{},DEFAULT_FISH_PROFILE)
        self.assertEqual(self.calls[-1]["readingGrowth"][0]["stance"],"changed")
        self.observe(4,1,"我有点犹豫要不要再看植物灯。")
        await self.fish._choose(self.state,{},DEFAULT_FISH_PROFILE)
        self.assertNotIn("stance",self.calls[-1]["readingGrowth"][0])

    async def test_another_subject_and_narrator_never_define_her_preference(self):
        self.observe(1,4,"我喜欢相机。植物灯的颜色偏暖。")
        self.observe(2,2,"作者说他喜欢植物灯。")
        await self.fish._choose(self.state,{},DEFAULT_FISH_PROFILE)
        for item in self.calls[-1].get("readingGrowth",[]):
            self.assertNotIn("stance",item)

    async def test_private_open_question_prefers_specific_evidence_not_generic_property(self):
        self.observe(1,3,"我好奇植物灯省电吗？","画面中有植物灯。")
        async def discover(terms,request):
            self.assertEqual(terms,["植物"])
            return dict(status="read",uid=UID,items=[dict(bvid=f"BV{i:010d}",title=title,author="甲")
                for i,title in enumerate(["植物灯开箱","相机功耗实测","植物灯功耗实测"],10)])
        self.fish.discover=discover
        await self.fish._choose(self.state,{},DEFAULT_FISH_PROFILE)
        self.assertEqual(self.calls[-1]["questionLeads"],[dict(id=2,question=0)])
        self.assertNotIn("省电",str(self.store.get(UID,"last-selection")))

    async def test_growth_reconstructed_from_distinct_grounded_readings_only(self):
        self.observe(1,7,"我偏爱蓝色植物灯。","蓝色植物灯正在发光。")
        self.observe(2,5,"我最喜欢蓝色植物灯。","只看见三只花盆。")
        self.observe(3,3,"我对蓝色植物灯改观了。","蓝色植物灯和白色植物灯的实测。")
        self.observe(4,0,"现在我对蓝色植物灯还有点犹豫。","画面里是蓝色植物灯。")
        self.fish=self.restart()
        await self.fish._choose(self.state,{},DEFAULT_FISH_PROFILE)
        await self.fish.diary.generate(self.state,self.today,{"apiKey":""},self.model,self.verify)
        selection,public,private=self.calls
        self.assertEqual(self.searches,[["植物"]])
        self.assertNotIn("readingGrowth",public)
        for call in (selection,private):
            thread,=call["readingGrowth"]
            self.assertEqual(thread["days"],2)
            self.assertEqual(thread["sourceId"],0)
            self.assertEqual([p["bvid"] for p in thread["history"]],["BV0000000001","BV0000000003"])
            self.assertIn("改观",thread["history"][-1]["thought"])
        self.assertNotIn("readingGrowth",str(self.store.get(UID,"last-selection")))
        self.assertNotIn("偏爱",str(self.fish.diary.public(UID,self.today,status="ready")))
        await self.fish.diary.generate(self.state,self.today,{"apiKey":""},self.model,self.verify)
        self.assertEqual(len(self.calls),3)

    async def test_growth_never_counts_same_video_same_day_or_disabled_private_history(self):
        self.observe(1,5,"我喜欢植物灯。")
        self.observe(1,3,"我喜欢植物灯。")
        await self.fish._choose(self.state,{},DEFAULT_FISH_PROFILE)
        self.assertNotIn("readingGrowth",self.calls[-1])
        self.observe(2,2,"我喜欢植物灯。")
        self.store.put("shared","reading-owner","43")
        await self.fish._choose(self.state,{},DEFAULT_FISH_PROFILE)
        self.assertNotIn("readingGrowth",self.calls[-1])
        self.store.put("shared","reading-owner",UID)
        self.state["settings"]["thoughts"]=False
        await self.fish._choose(self.state,{},DEFAULT_FISH_PROFILE)
        self.assertNotIn("readingGrowth",self.calls[-1])

    async def test_growth_is_removed_on_overflow_and_revocation_discards_inflight_choices(self):
        self.observe(1,4,"我喜欢植物灯。")
        self.observe(2,3,"植物灯让我改观了。")
        async def overflow(config,prompt,material):
            self.calls.append(material)
            if len(self.calls)==1:
                self.assertIn("readingGrowth",material)
                raise ContextLimit(400)
            self.assertNotIn("readingGrowth",material)
            self.store.put("shared","reading-owner","43")
            return {"picks":[0]}
        self.fish.model_call=overflow
        self.assertEqual(await self.fish._choose(self.state,{},DEFAULT_FISH_PROFILE),[])
        self.assertEqual(len(self.calls),2)

    async def test_cross_day_question_and_new_evidence_stay_private_and_authorized(self):
        self.save(1,3,QUESTION)
        self.observe(2,1,"我得再对照植物灯的颜色。")
        self.observe(3,0,"我还是觉得植物灯的颜色可能影响叶片。")
        self.fish = self.restart()
        await self.fish._choose(self.state,{},DEFAULT_FISH_PROFILE)
        await self.fish.diary.generate(self.state,self.today,{"apiKey":""},self.model,self.verify)
        selection,public,private = self.calls
        self.assertEqual(selection["candidateLinks"],[dict(id=0,interests=[0],questions=[0])])
        self.assertEqual(self.searches,[["植物"]])
        self.assertEqual(private["earlierQuestions"][0]["laterEvidence"]["bvid"],"BV0000000002")
        self.assertEqual(private["followUps"],[dict(sourceId=0,excerpt="比较植物灯的颜色与叶片生长。",
            questionSource="BV0000000001",questionDay=day_at(NOW-3*86400))])
        self.assertNotIn("followUps",public)
        self.assertNotIn(QUESTION,str(public))
        self.assertNotIn(QUESTION,str(self.store.get(UID,"last-selection")))
        self.assertNotIn(QUESTION,str(self.fish.diary.public(UID,self.today,status="ready")))

    async def test_today_resolved_question_does_not_drive_more_picks_but_can_inform_private_diary(self):
        self.save(1,2,QUESTION)
        self.observe(2,0,"我已经弄清植物灯的颜色对叶片有什么影响了。")
        await self.fish._choose(self.state,{},DEFAULT_FISH_PROFILE)
        self.assertNotIn("earlierQuestions",self.calls[0])
        self.assertEqual(self.calls[0]["candidateLinks"][0]["questions"],[])
        self.assertEqual(self.searches,[["植物"]])
        await self.fish.diary.generate(self.state,self.today,{"apiKey":""},self.model,self.verify)
        self.assertEqual(self.calls[-1]["followUps"][0]["questionSource"],"BV0000000001")

    async def test_previous_view_needs_both_old_and_new_evidence_and_different_video(self):
        self.observe(1,4,"我偏爱蓝色植物灯。","蓝色植物灯的耗电量。")
        self.observe(2,3,"我觉得蓝色植物灯最好。","花盆有三个孔。")
        self.observe(3,2,"我喜欢蓝色植物灯。","蓝色植物灯在发光。")
        self.observe(3,0,"我对蓝色植物灯改观了。","对照蓝色植物灯的耗电量。")
        self.observe(4,0,"我喜欢蓝色植物灯。","画面中只有花盆。")
        await self.fish.diary.generate(self.state,self.today,{"apiKey":""},self.model,self.verify)
        public,private = self.calls
        self.assertNotIn("followUps",public)
        self.assertNotIn("earlierQuestions",private)
        pair, = private["followUps"]
        self.assertEqual(pair["previousView"]["bvid"],"BV0000000001")
        self.assertEqual(pair["previousView"]["thought"],"我偏爱蓝色植物灯。")
        self.assertEqual(pair["sourceId"],0)

    async def test_old_views_dropped_on_overflow_and_revoked_owner_cannot_commit(self):
        self.observe(1,1,"我觉得植物灯的颜色很暖。")
        self.observe(2,0,"我还是觉得植物灯的颜色得多看看。")
        async def provider(model,prompt,material):
            self.calls.append(material)
            if "sources" in material:
                return dict(summary=None,publicDiary=None,reply=None)
            if len(self.calls)==2:
                self.assertIn("followUps",material)
                raise ContextLimit(400)
            self.assertNotIn("followUps",material)
            self.store.put("shared","reading-owner","43")
            return dict(privateDiary=dict(text="换了主人",refs=[dict(id=0,evidenceIndex=0)]))
        await self.fish.diary.generate(self.state,self.today,{"apiKey":""},provider,self.verify)
        self.assertEqual(len(self.calls),3)
        self.assertTrue(self.restart().diary.pending(UID,self.today,True))

    async def test_linked_candidate_may_still_be_declined_without_extra_requests(self):
        self.save(1,1,QUESTION)
        async def decline(config,prompt,material):
            self.calls.append(material)
            return {"picks":[]}
        self.fish.model_call=decline
        self.assertEqual(await self.fish._choose(self.state,{},DEFAULT_FISH_PROFILE),[])
        self.assertEqual(len(self.calls),1)
        self.assertEqual(self.searches,[["植物"]])
        self.assertEqual(self.store.get(UID,"last-selection")["counts"]["picked"],0)
        self.assertEqual(self.calls[0]["candidateLinks"][0]["id"],0)

    async def test_diary_http_overflow_keeps_local_book_and_citations_for_the_submitted_subset(self):
        self.save(1,1,QUESTION)
        for n in range(2,15):
            self.save(n,0,"私册里的叶片"+str(n))
        requests = []
        async def respond(reader, writer):
            header = await reader.readuntil(b"\r\n\r\n")
            length = next(int(line.split(b":")[1]) for line in header.lower().splitlines() if line.startswith(b"content-length:"))
            request = json.loads(await reader.readexactly(length))
            material = json.loads(request["messages"][-1]["content"])
            requests.append((request["max_tokens"],material))
            if len(requests) in (1,3):
                status = 400 if len(requests)==1 else 200
                body = {"error":{"code":"context_length_exceeded"}}
            else:
                status = 200
                field = "privateSources" if "privateSources" in material else "sources"
                ref = {"id":material[field][0]["id"],"evidenceIndex":0}
                entry = {"text":"又长出了一片新叶。","refs":[ref]}
                answer = ({"privateDiary":entry} if field=="privateSources"
                          else {"summary":None,"publicDiary":entry,"reply":None})
                body = {"choices":[{"message":{"content":json.dumps(answer)}}]}
            raw = json.dumps(body).encode()
            writer.write(f"HTTP/1.1 {status} Result\r\nContent-Length: {len(raw)}\r\nConnection: close\r\n\r\n".encode()+raw)
            await writer.drain()
            writer.close()
        server = await asyncio.start_server(respond, "127.0.0.1", 0)
        config = dict(baseUrl=f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}",model="fixture",apiKey="")
        async with server:
            await self.fish.diary.generate(self.state,self.today,config,complete,self.verify)
        self.assertEqual([r[0] for r in requests],[4096,2048,4096,2048])
        self.assertEqual([len(r[1]["sources"]) for r in requests[:2]],[13,10])
        self.assertEqual([len(r[1]["privateSources"]) for r in requests[2:]],[13,8])
        self.assertNotIn("私册",str(requests[:2]))
        self.assertNotIn(QUESTION,str(requests[:2]))
        book = self.restart().diary
        self.assertEqual(len(book._materials(UID,self.today)),13)
        self.assertEqual(len(book._thoughts(UID,self.today)),13)
        self.assertEqual(book.public(UID,self.today,status="ready")["publicDiary"]["refs"],["BV0000000005"])
        self.assertFalse(book.pending(UID,self.today,True))

    async def test_retry_does_not_accept_citations_for_omitted_videos(self):
        self.state["settings"]["thoughts"] = False
        for n in range(12):
            self.save(n,0,"私人")
        async def hallucinate(config,prompt,material):
            self.calls.append(material)
            if len(self.calls)==1:
                raise ContextLimit(422)
            return dict(summary=None,reply=None,publicDiary={"text":"没给的内容","refs":[{"id":0,"evidenceIndex":0}]})
        with self.assertRaises(FishError):
            await self.fish.diary.generate(self.state,self.today,{"apiKey":""},hallucinate,self.verify)
        self.assertEqual(len(self.calls),2)
        self.assertTrue(self.restart().diary.pending(UID,self.today,False))

    async def test_private_retry_cancelled_on_revocation_and_repeated_rejection_is_bounded(self):
        self.save(1,0,"私人")
        async def revoke(config,prompt,material):
            self.calls.append(material)
            if "sources" in material:
                return dict(summary=None,publicDiary=None,reply=None)
            self.state["settings"]["thoughts"] = False
            raise ContextLimit(400)
        await self.fish.diary.generate(self.state,self.today,{"apiKey":""},revoke,self.verify)
        self.assertEqual(len(self.calls),2)
        self.state["settings"]["thoughts"] = True
        async def reject(*args):
            self.calls.append(args[-1])
            raise ContextLimit(400)
        with self.assertRaises(ContextLimit):
            await self.fish.diary.generate(self.state,self.today,{"apiKey":""},reject,self.verify)
        self.assertEqual(len(self.calls),4)
        self.assertTrue(self.restart().diary.pending(UID,self.today,True))

    async def test_subtitle_recovery_keeps_original_ids_and_rejects_omitted_cues(self):
        bvid = "BV0000000001"
        async def read(request):
            return dict(uid=UID,status="material",page=1,bvid=bvid,cid="55",title="植物",
                        url=f"https://www.bilibili.com/video/{bvid}/?p=1",
                        cues=[dict(text="原文"+str(i),at=i,end=i+1) for i in range(6)])
        async def provider(model,prompt,material):
            self.calls.append(material)
            if len(material["cues"]) == 6:
                raise ContextLimit(400)
            return dict(summary="一片新叶",thought="真好",references=[reference])
        self.fish.read, self.fish.model_call = read, provider
        reference = 4
        value = await self.fish._observe_video(self.state,{"apiKey":""},bvid,DEFAULT_FISH_PROFILE,None,None)
        self.assertEqual(value["evidence"][0]["text"],"原文4")
        self.assertEqual([c["id"] for c in self.calls[1]["cues"]],[0,2,4])
        reference = 1
        with self.assertRaises(FishError):
            await self.fish._observe_video(self.state,{"apiKey":""},bvid,DEFAULT_FISH_PROFILE,None,None)

    async def test_selection_and_vision_recheck_account_and_preserve_frame_pairing(self):
        async def provider(config,prompt,material,*images):
            self.calls.append((material,images))
            if len(self.calls) in (1,3):
                raise ContextLimit(400)
            if images:
                return dict(summary="一片新叶",thought="",references=[dict(id=0,description="新叶")])
            return dict(picks=[0])
        async def frames(bvid,page,cid):
            return dict(uid=UID,status="frames",bvid=bvid,page=page,cid=cid,
                        frames=[dict(at=1,jpeg=b"first"),dict(at=2,jpeg=b"second")])
        self.fish.model_call, self.fish.frames = provider, frames
        items = await self.fish._choose(self.state,{},DEFAULT_FISH_PROFILE)
        record = dict(bvid=items[0]["bvid"],page=1,cid="1")
        await self.fish._from_frames(self.state,{"apiKey":""},record,DEFAULT_FISH_PROFILE)
        self.assertEqual(self.calls[-1][1],([b"first"],))
        self.assertEqual(record["frames"][0]["at"],1)

    async def test_questions_inform_selection_and_private_diary_after_restart_but_not_public_outputs(self):
        self.save(1,1,QUESTION)
        self.save(2,0,"我喜欢新长的叶子。")
        self.fish = self.restart()
        selected = await self.fish._choose(self.state,{},DEFAULT_FISH_PROFILE)
        self.assertEqual([item["title"] for item in selected],["植物灯实测"])
        self.assertEqual(self.searches,[["植物"]])
        await self.fish.diary.generate(self.state,self.today,{"apiKey":""},self.model,self.verify)
        selection,public,private = self.calls
        self.assertEqual(selection["earlierQuestions"][0]["question"],QUESTION)
        self.assertEqual(private["earlierQuestions"],selection["earlierQuestions"])
        self.assertNotIn("earlierQuestions",public)
        self.assertNotIn(QUESTION,json.dumps(public,ensure_ascii=False))
        self.assertNotIn(QUESTION,str(self.fish.diary.public(UID,self.today,status="ready")))
        self.assertEqual(len(private["privateSources"]),1)

    async def test_disabled_thoughts_or_another_reading_owner_never_import_old_questions(self):
        self.save(1,1,QUESTION)
        self.state["settings"]["thoughts"] = False
        await self.fish._choose(self.state,{},DEFAULT_FISH_PROFILE)
        self.state["settings"]["thoughts"] = True
        self.store.put("shared","reading-owner","43")
        await self.fish._choose(self.state,{},DEFAULT_FISH_PROFILE)
        self.assertNotIn("earlierQuestions",str(self.calls))
        self.assertNotIn(QUESTION,str(self.calls))

    async def test_change_of_reading_owner_discards_inflight_choice(self):
        self.save(1,1,QUESTION)
        async def change_owner(*args):
            self.store.put("shared","reading-owner","43")
            return await self.model(*args)
        self.fish.model_call = change_owner
        self.assertEqual(await self.fish._choose(self.state,{},DEFAULT_FISH_PROFILE),[])
        self.assertIn("earlierQuestions",self.calls[0])

    async def test_today_never_crowds_out_three_older_unresolved_questions(self):
        for i in range(1,6):
            self.save(i,i,"我好奇第%d片叶子什么时候长出来？"%i)
        for i in range(10,19):
            self.save(i,0,"我好奇今天的叶片？")
        self.save(20,1,"我好奇湿度有影响吗？我已经弄清了。")
        questions = self.fish.diary.prior_questions(self.state,self.today)
        self.assertEqual([q["day"] for q in questions],[day_at(NOW-i*86400) for i in range(1,4)])
        self.assertNotIn("湿度",str(questions))

    async def test_later_private_clue_and_resolution_need_the_same_topic_and_fresh_source(self):
        self.save(1,4,QUESTION)
        self.save(2,3,"我已经弄清植物灯的颜色了。")  # No matching video evidence.
        self.assertTrue(self.fish.diary.prior_questions(self.state,self.today))
        def discovery(n,age,thought):
            bvid = f"BV{n:010d}"
            self.fish.diary.remember(UID,dict(bvid=bvid,page=1,title="灯光",createdAt=NOW-age*86400,
                url=f"https://www.bilibili.com/video/{bvid}/?p=1",thought=thought,status="summarized",
                evidence=[{"text":"实验比较了植物灯的颜色和叶片变化。"}]))
        discovery(3,2,"我在对照植物灯的颜色和叶片。")
        result = self.restart().diary.prior_questions(self.state,self.today)
        self.assertEqual(result[0]["laterEvidence"]["bvid"],"BV0000000003")
        self.assertNotIn("laterEvidence",str(self.fish.diary.reading_questions(self.state,NOW)))
        discovery(4,1,"我已经弄清植物灯的颜色和叶片的关系了。")
        self.assertEqual(self.restart().diary.prior_questions(self.state,self.today),[])
        self.assertNotIn(QUESTION,str(self.fish.diary.public(UID,self.today,status="ready")))

    async def test_relevant_older_question_can_beat_three_recent_unrelated_ones(self):
        self.save(1,15,QUESTION)
        for i in range(2,7):
            self.save(i,i,"我好奇湖面什么时候结冰？")
        await self.fish._choose(self.state,{},DEFAULT_FISH_PROFILE)
        self.assertEqual(self.calls[0]["earlierQuestions"][0]["question"],QUESTION)
        self.assertEqual(self.searches,[["植物"]])
