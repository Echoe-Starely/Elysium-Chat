"""Participation, scheduling and delivery rules for an OS-managed QQ session."""
import asyncio
import hashlib
import json
import importlib.util
from pathlib import Path
import math
import random
import re
import time
from typing import NamedTuple


_spec = importlib.util.spec_from_file_location("chat_owner", Path(__file__).with_name("chat_owner.py"))
owner = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(owner)


class Job(NamedTuple):
    revision: int
    account: str
    kind: str
    target: str
    sender: str
    ident: str
    text: str
    spoken: str
    reason: str
    marker: int
    manual: int
    scheduled: bool = False
    allow_contact: bool = False

    @property
    def topic(self):
        return self.reason in ("idle", "main-contact")

    @property
    def optional(self):
        return self.reason != "direct" and not self.scheduled


def install(db):
    owner.install(db)
    columns = {r[1] for r in db.execute("PRAGMA table_info(messages)")}
    with db:
        if "sender_id" not in columns:
            db.execute("ALTER TABLE messages ADD COLUMN sender_id TEXT NOT NULL DEFAULT ''")
            db.execute("UPDATE messages SET sender_id=target WHERE kind='private' AND direction='incoming'")
            db.execute("UPDATE messages SET sender_id=account WHERE direction='outgoing'")
        if "automatic" not in columns:
            db.execute("ALTER TABLE messages ADD COLUMN automatic INTEGER NOT NULL DEFAULT 0")
        db.executescript("""
            CREATE INDEX IF NOT EXISTS recent_speakers ON messages(account,kind,target,sender_id,ts);
            CREATE TABLE IF NOT EXISTS reply_trace(
                account TEXT, kind TEXT, target TEXT, event TEXT, received INTEGER, updated INTEGER,
                stage TEXT, detail TEXT, steps TEXT, policy TEXT DEFAULT '', confirmed INTEGER DEFAULT 0,
                PRIMARY KEY(account,kind,target,event));
            CREATE INDEX IF NOT EXISTS reply_pending ON reply_trace(account,stage);
            CREATE TRIGGER IF NOT EXISTS remove_reply_trace AFTER DELETE ON messages
                WHEN OLD.direction='incoming' BEGIN
                    DELETE FROM reply_trace WHERE account=OLD.account AND kind=OLD.kind
                        AND target=OLD.target AND event=OLD.id;
                END;
            CREATE TABLE IF NOT EXISTS chat_topic_day(account TEXT, day TEXT, attempts INTEGER,
                confirmed INTEGER, last_attempt INTEGER, PRIMARY KEY(account,day));
            CREATE TABLE IF NOT EXISTS chat_topic_attempt(account TEXT, kind TEXT, target TEXT,
                ts INTEGER, PRIMARY KEY(account,kind,target));
            CREATE TABLE IF NOT EXISTS chat_scheduled_slot(account TEXT, day TEXT, slot TEXT,
                PRIMARY KEY(account,day,slot));
            CREATE TABLE IF NOT EXISTS chat_main_interval(account TEXT PRIMARY KEY, target TEXT NOT NULL,
                minutes INTEGER NOT NULL, next_due INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS chat_turn_memory(account TEXT, kind TEXT, target TEXT, speaker TEXT,
                trigger TEXT, request TEXT, reply TEXT, ts INTEGER, PRIMARY KEY(account,kind,target,trigger));
            CREATE INDEX IF NOT EXISTS chat_person_memory ON chat_turn_memory(account,speaker,ts);
        """)
        if not db.execute("PRAGMA table_info(chat_private_activity)").fetchone():
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS chat_private_activity(account TEXT, target TEXT,
                ts INTEGER NOT NULL, state TEXT NOT NULL, PRIMARY KEY(account,target))""")
            # Older histories did not distinguish idle sends from direct replies.
            # A traced live turn after the last attempt can still open a topic.
            db.execute("""INSERT OR IGNORE INTO chat_private_activity
                SELECT m.account,m.target,m.ts,CASE WHEN m.direction='outgoing' THEN 'waiting'
                    WHEN p.ts>=m.ts THEN 'reviewed' ELSE 'ready' END
                FROM messages m LEFT JOIN chat_topic_attempt p
                    ON p.account=m.account AND p.kind=m.kind AND p.target=m.target
                LEFT JOIN private_inbox_floor f ON f.account=m.account AND f.target=m.target
                WHERE m.kind='private' AND m.automatic=0 AND m.ts>=coalesce(f.since,0) AND (m.direction='outgoing' OR
                    (m.sender_id=m.target AND EXISTS (SELECT 1 FROM reply_trace t
                     WHERE t.account=m.account AND t.kind=m.kind AND t.target=m.target AND t.event=m.id)))
                ORDER BY m.ts DESC,m.rowid DESC""")


def forget_private(db, account, target):
    db.execute("DELETE FROM chat_private_activity WHERE account=? AND (? IS NULL OR target=?)",
               (account,target,target))


def closes_topic(text):
    return bool((owner.STOP.search(text) and not owner.deferred(text)) or re.fullmatch(
        r"(?:晚安|我?先(?:去)?(?:忙|睡)|先不聊|先这样|我(?:正?在|要)开会)(?:了|啦|吧)?[。！!~～]*", text.strip()))


def private_activity(db, account, target, direction, ts, automatic, imported, text=""):
    """Called in the same transaction as a new private message or QQ receipt."""
    if imported or (automatic and automatic not in ("idle", "main-contact")):
        return
    # A delayed history item cannot release a hold. A live reply in the same
    # second as our receipt can, since the inbox already rejected duplicates.
    state = "ready" if direction == "incoming" and not closes_topic(text) else "waiting"
    db.execute("""INSERT INTO chat_private_activity VALUES(?,?,?,?)
        ON CONFLICT(account,target) DO UPDATE SET ts=excluded.ts,state=excluded.state
        WHERE excluded.ts>=ts""", (account,target,ts,state))


class ReplyTrace:
    """No message bodies, provider responses or secrets. Retention follows the inbox."""
    def __init__(self, db):
        self.db = db
        with db:
            columns = {r[1] for r in db.execute("PRAGMA table_info(reply_trace)")}
            # NULL keeps older traces distinguishable from a sub-millisecond phase.
            for name in ("received_ms", "model_ms", "generated_ms", "send_ms", "ended_ms",
                         "recent_hits", "older_hits", "pinned_hits", "fact_hits", "correction_hits"):
                if name not in columns:
                    db.execute(f"ALTER TABLE reply_trace ADD COLUMN {name} INTEGER")
            db.execute("""UPDATE reply_trace SET stage='waiting',detail='等待恢复'
                          WHERE stage IN ('queued','preparing') AND policy!='' AND confirmed=0""")
            db.execute("""UPDATE reply_trace SET stage='stopped',detail=CASE
                            WHEN stage='sending' THEN '发送结果待核对，未重发'
                            WHEN confirmed>0 THEN '部分已确认，未重发'
                            ELSE '进程中断，未重发' END
                          WHERE stage IN ('received','queued','preparing','model','generated','sending','part')""")

    def receive(self, key):
        ms = int(time.time()*1000)
        now = ms//1000
        self.db.execute("""INSERT OR IGNORE INTO reply_trace
            (account,kind,target,event,received,updated,received_ms,stage,detail,steps)
            VALUES(?,?,?,?,?,?,?,'received','已收到','收件')""", (*key,now,now,ms))

    def advance(self, key, stage, detail, step="", policy="", *, commit=True, recall=None):
        if not key:
            return
        def update():
            ms = int(time.time()*1000)
            hits = [len(recall.get(k, ())) for k in ("recent","older","pinned")] if recall else [None]*3
            # Local first-pass evidence counts only. They cannot establish what
            # the model used, and no original claim, location or source ID is copied.
            facts = recall.get("currentFacts", ()) if recall else ()
            hits.extend((len(facts),sum(bool(f.get("supersedes") or f.get("corrected"))
                                         for f in facts)) if recall else (None,None))
            self.db.execute("""UPDATE reply_trace SET stage=?,detail=?,updated=?,
                policy=CASE WHEN ?='preparing' THEN policy ELSE ? END,
                model_ms=coalesce(model_ms,?), generated_ms=coalesce(generated_ms,?),
                send_ms=coalesce(send_ms,?), ended_ms=?,
                recent_hits=coalesce(?,recent_hits), older_hits=coalesce(?,older_hits),
                pinned_hits=coalesce(?,pinned_hits), fact_hits=coalesce(?,fact_hits),
                correction_hits=coalesce(?,correction_hits),
                steps=CASE WHEN ?='' OR instr(steps,?) THEN steps ELSE steps||' · '||? END,
                confirmed=confirmed+? WHERE account=? AND kind=? AND target=? AND event=?""",
                (stage,detail,ms//1000,stage,policy,
                 ms if stage=="model" else None, ms if stage=="generated" else None,
                 ms if stage=="sending" else None,
                 ms if stage in ("sent","partial","unknown","stopped","skipped","part") else None,
                 *hits,step,step,step,int(stage=="part"),*key))
        if commit:
            with self.db:
                update()
        else:
            update()

    def finish(self, key, reason):
        if key:
            with self.db:
                ms = int(time.time()*1000)
                self.db.execute("""UPDATE reply_trace SET stage='stopped', updated=?,ended_ms=?,policy='',detail=?
                    WHERE account=? AND kind=? AND target=? AND event=?
                    AND stage IN ('queued','preparing','model','generated','part')""",
                    (ms//1000,ms,reason,*key))

    def reset(self, account, reconnect):
        if not account:
            return
        with self.db:
            if reconnect:
                self.db.execute("""UPDATE reply_trace SET stage='waiting',detail='等待重新连接'
                    WHERE account=? AND stage IN ('queued','preparing') AND policy!='' AND confirmed=0""",(account,))
            self.db.execute("""UPDATE reply_trace SET stage='stopped',policy='',detail=CASE
                    WHEN confirmed>0 THEN '部分已确认，未重发' ELSE '会话或设置已变化' END
                WHERE account=? AND (stage IN ('queued','preparing','model','generated','part')
                    OR (stage='waiting' AND ?=0))""",(account,reconnect))

    @staticmethod
    def metrics(row, include_recall):
        result = {}
        start, model, generated, send, end = (row[k+"_ms"] for k in
                                               ("received","model","generated","send","ended"))
        for name, a, b in (("totalMs",start,end), ("prepareMs",start,model),
                           ("modelMs",model,generated or end), ("sendMs",send,end)):
            if a is not None and b is not None and 0 <= b-a <= 86400000:
                result[name] = b-a
        if include_recall and row["recent_hits"] is not None:
            result["recall"] = {k: row[k+"_hits"] for k in ("recent","older","pinned")}
        return result

    def entries(self, account, kind, target, *, include_recall=False):
        rows = self.db.execute("""SELECT * FROM reply_trace WHERE account=? AND kind=? AND target=?
                                  ORDER BY rowid DESC LIMIT 50""",(account,kind,target))
        return {"items":[dict(id=r["event"],at=r["received"],updated=r["updated"],stage=r["stage"],
                              detail=r["detail"],steps=r["steps"],confirmed=r["confirmed"],
                              **self.metrics(r,include_recall)) for r in rows]}

    @staticmethod
    def policy(config):
        # Queue recovery never requires a second copy of a provider key.
        fields = {k:v for k,v in config.items() if k!="model"}
        fields["model"] = {k:v for k,v in config["model"].items() if k!="apiKey" and not k.startswith("_")}
        return hashlib.sha256(json.dumps(fields,sort_keys=True).encode()).hexdigest()

    def waiting(self, account):
        return self.db.execute("""SELECT t.*,m.text,m.ts,m.rowid AS source_row FROM reply_trace t
            JOIN messages m ON m.account=t.account AND m.kind=t.kind AND m.target=t.target
                AND m.id=t.event AND m.direction='incoming'
            WHERE t.account=? AND t.stage='waiting' AND t.confirmed=0 AND t.model_ms IS NULL
                AND t.send_ms IS NULL ORDER BY t.rowid""",(account,)).fetchall()


def day(ts):
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def quiet_at(rules, timestamp):
    if not rules.get("quietHours"):
        return False
    start, end = rules["quietStart"], rules["quietEnd"]
    local = time.strftime("%H:%M", time.localtime(timestamp))
    return start <= local < end if start < end else local >= start or local < end


def main_cap(account, date):
    return 2 + (hashlib.sha256((account + date).encode()).digest()[0] % 2)


def confirmed_main(db, account, target, ts):
    db.execute("""INSERT INTO chat_topic_day VALUES(?,?,0,1,?)
                  ON CONFLICT(account,day) DO UPDATE SET confirmed=confirmed+1""", (account, day(ts), ts))
    db.execute("UPDATE chat_main_interval SET next_due=max(next_due, ? + minutes*60) WHERE account=? AND target=?",
               (ts,account,target))


def saved_turn(db, job, answer):
    if job.topic or not job.sender or not answer:
        return
    with db:
        db.execute("""INSERT INTO chat_turn_memory VALUES(?,?,?,?,?,?,?,?)
            ON CONFLICT(account,kind,target,trigger) DO UPDATE SET reply=excluded.reply,ts=excluded.ts""",
                   (job.account, job.kind, job.target, job.sender, job.ident, job.text[:1500], answer[:4000], int(time.time())))
        db.execute("""DELETE FROM chat_turn_memory WHERE account=? AND rowid IN
            (SELECT rowid FROM chat_turn_memory WHERE account=? ORDER BY ts DESC,rowid DESC LIMIT -1 OFFSET 2000)""",
                   (job.account, job.account))


def memories(db, job, authorized):
    if not job.sender:
        return []
    rows = db.execute("""SELECT kind,target,speaker,request,reply,ts FROM chat_turn_memory WHERE account=?
        AND speaker=? AND NOT(kind=? AND target=?) ORDER BY ts DESC,rowid DESC LIMIT 80""",
                      (job.account, job.sender, job.kind, job.target))
    allowed = [dict(r) for r in rows if authorized(r["kind"], r["target"])
               and (job.kind == "private" or r["kind"] == "group")][:4]
    if not allowed:
        return []
    return [{"role": "user", "content": json.dumps({"type":"confirmed_conversation_history",
             "records":list(reversed(allowed))}, ensure_ascii=False)}]


def context_for_topic(db, job, count):
    rows = db.execute("""SELECT sender_id,sender,direction,text,ts FROM messages WHERE account=? AND kind=? AND target=?
        ORDER BY ts DESC,rowid DESC LIMIT ?""", (job.account, job.kind, job.target, count)).fetchall()
    return [{"role":"user", "content":json.dumps({"type":"recent_qq_conversation", "messages":
            [dict(r, text=r["text"][:1200]) for r in reversed(rows)]}, ensure_ascii=False)}] if rows else []


def conversation_context(db, job):
    window = 90 if job.reason == "interject" else 300
    rows = db.execute("""SELECT sender_id,sender,direction,text FROM messages
        WHERE account=? AND kind=? AND target=? AND ts>=? AND rowid<?
        AND (?='interject' OR sender_id=? OR direction='outgoing')
        ORDER BY rowid DESC LIMIT 12""",
        (job.account, job.kind, job.target, time.time()-window, job.marker, job.reason, job.sender)).fetchall()
    if not rows:
        return []
    content = {"type":"current_qq_conversation", "messages":[dict(r, text=r["text"][:1200]) for r in reversed(rows)]}
    return [{"role":"user", "content":json.dumps(content, ensure_ascii=False)}]


def event_content(job, content, behavior):
    if job.reason == "direct" and not behavior.get("followUp"):
        return content
    # Operation metadata occupies a user content block. The system message contains
    # only the persona and instructions authored in the panel.
    meta = {"event":job.reason, "optional":job.optional, "followUp":bool(behavior.get("followUp")),
            "maxReplyCharacters":behavior.get("replyChars",4000)}
    meta["operation"] = {"idle":"start_conversation_topic", "main-contact":"start_conversation_topic",
                         "interject":"join_group_conversation", "continue":"continue_conversation",
                         "direct":"reply_to_message"}[job.reason]
    if job.scheduled:
        meta["operation"] = "send_scheduled_greeting"
    if job.optional:
        meta["silentResponse"] = "[SKIP]"
    record = json.dumps(meta, ensure_ascii=False)
    if job.topic:
        return record
    if isinstance(content, list):
        return [{"type":"text","text":record}] + content
    return record + "\n" + content


def natural_reply_hint(job):
    """Select fixed, advisory wording only. Never replay QQ text as instructions."""
    if job.scheduled or job.reason not in ("direct", "continue", "interject"):
        return None
    text = job.text.strip()
    # Only a standalone greeting qualifies. A caption, quote or follow-up may
    # carry the actual question, even if the speaker just wrote "你好".
    if text == job.spoken.strip() and re.fullmatch(
            r"(?:你好[呀啊]?|早(?:安|上好)?|晚上好|晚安|嗨|hi|hello|谢谢[啦你]?|收到|好[的呀哒]?|嗯+|ok)[！!。~～]*",
            text, re.I):
        style = "单纯招呼或确认，简短接一句就好，不用另起话题。"
    elif re.search(r"`|https?://|详细|展开|具体步骤|逐步|举例|代码|脚本|命令|报错|排查|教程|"
                   r"\b(?:json|sql|python|traceback|explain|details?)\b", text, re.I):
        style = "结合本轮完整要求，讲清必要的步骤和依据，保留所需代码与格式。"
    elif len(text) <= 24 and "\n" not in text:
        style = "简短闲聊顺着对方的话接一两句，听到心事先回应感受。"
    else:
        style = "把这轮消息连起来读，回应重点和补充细节，不逐句复述。"
    guidance = ("以人设和回复规则为先。" + style +
                "技术问题和明确要求按需完整回答。避免重复上轮的开场、口头禅和收尾，不刻意夸赞或附和。"
                "不靠反问续聊，需要澄清或对方希望你提问时再问。")
    return {"role":"user", "content":json.dumps({"type":"qq_reply_style", "guidance":guidance}, ensure_ascii=False)}


def apply_reasoning(request, mode):
    if mode not in ("quick", "auto", "deep"):
        return
    enabled = mode != "quick" and request.get("tool_choice") != "required" and not isinstance(request.get("tool_choice"), dict)
    request["thinking"] = {"type":"enabled" if enabled else "disabled"}
    if enabled:
        recent = [m["content"] for m in request["messages"] if m["role"] == "user"][-3:]
        greeting = re.compile(r"(你好|早上好|晚上好|晚安|早安|hi|hello|嗨)[！!。~～\s]*", re.I)
        simple = mode == "auto" and recent and all(isinstance(c,str) and greeting.fullmatch(c.strip()) for c in recent)
        request["reasoning_effort"] = "low" if simple else "high"
        if request.get("tools"):
            # Persisted assistant history lacks its private reasoning. Keep real tool
            # turns intact; replay prior public messages with their original attribution.
            request["messages"] = [
                {"role":"user","content":json.dumps({"type":"confirmed_assistant_history","text":m.get("content")}, ensure_ascii=False)}
                if m["role"] == "assistant" and not m.get("tool_calls") and "reasoning_content" not in m
                else m for m in request["messages"]]


def reply_parts(text, rules, available):
    b = rules.get("behavior") or {}
    total = b.get("replyChars",4000)
    out = text.strip()
    clipped = len(out) > total
    url_pattern = r"(?:https?://|www\.)[^\s<>，。！？；“”《》]+"
    if clipped:
        end = total-1
        for url in re.finditer(url_pattern,out):
            if url.start() < end < url.end():
                end = url.start()
                break
        before = out[:end].rstrip()
        if before.count("```") % 2:
            before = before[:before.rfind("```")].rstrip()
        out = (before+"…") if before else ""
    if not out or available == 0:
        return [], clipped or bool(out)
    if not rules.get("splitReplies") or "`" in out:
        return [out], clipped
    mode = b.get("splitMode","lines")
    paragraphs = [line.strip() for line in out.splitlines() if line.strip()]
    if mode == "lines":
        return paragraphs[:available], clipped or len(paragraphs) > available
    limit, slots = b.get("partChars",40), min(available,b.get("maxParts",4))
    parts = []
    for index, paragraph in enumerate(paragraphs):
        if mode == "sentence" and parts and re.search(r"[,，、：:]$", parts[-1]):
            paragraph = parts.pop() + paragraph
        while paragraph:
            if len(parts) >= slots:
                return parts, True
            # A complete URL may exceed a bubble's limit. Avoid cutting a URL at a
            # punctuation mark that happens to be a sentence boundary in ordinary text.
            urls = list(re.finditer(url_pattern, paragraph))
            ends = [m.end() for m in re.finditer(r"[。！？!?]+[”’」』）)\]】》~～♪]*|\.(?=\s|$)", paragraph)
                    if not any(u.start() < m.end() < u.end() for u in urls)]
            remaining_slots = max(1, slots-len(parts)-(len(paragraphs)-index-1))
            min_chars = max(0, min(limit,len(paragraph)-(remaining_slots-1)*limit))
            fitting = [e for e in ends if min_chars <= e <= limit]
            if mode == "sentence" and ends:
                end = ends[0]
            elif fitting:
                end = fitting[0]
            elif mode == "sentence" or len(paragraph) <= limit:
                end = len(paragraph)
            else:
                boundaries = [m.end() for m in re.finditer(r"[，、,；;：:\s]", paragraph[:limit]) if m.end() >= min_chars]
                end = boundaries[-1] if boundaries else limit
                for url in urls:
                    if url.start() < end < url.end():
                        end = url.start() or url.end()
                        break
            part = paragraph[:end].strip()
            if part:
                parts.append(part)
            paragraph = paragraph[end:].strip()
    return parts, clipped


async def wait_until(deadline, valid):
    while valid():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return True
        await asyncio.sleep(min(.25, remaining))
    return False


class Planner:
    def __init__(self, db):
        self.db = db
        self.reset()

    def reset(self):
        self.dialogues, self.interjections, self.handovers = {}, {}, {}
        self.latest_direct = {}
        self.enabled_at = time.time()
        self.next_tick = None

    def takeover(self, kind, target):
        scope = kind, target
        self.handovers[scope] = self.handovers.get(scope,0) + 1
        self.dialogues = {k:t for k,t in self.dialogues.items() if k[:2] != scope}

    def marker(self, account, kind, target, speaker=""):
        sql = "SELECT ifnull(max(rowid),0) FROM messages WHERE account=? AND kind=? AND target=? AND direction='incoming'"
        params = (account,kind,target)
        if speaker:
            sql += " AND sender_id=?"
            params += (speaker,)
        return self.db.execute(sql, params).fetchone()[0]

    def topic_marker(self, account, target):
        # Include manual sends synced from another QQ client. Our own
        # confirmed parts must not invalidate the rest of the same topic.
        return self.db.execute("""SELECT ifnull(max(rowid),0) FROM messages
            WHERE account=? AND kind='private' AND target=? AND automatic=0""", (account,target)).fetchone()[0]

    def awaiting_reply(self, account, target):
        return self.db.execute("""SELECT 1 FROM chat_private_activity
            WHERE account=? AND target=? AND state='waiting'""", (account,target)).fetchone() is not None

    def private_topic_ready(self, account, target):
        # Only a live incoming turn can rearm an idle friend. Imported history
        # and automatic answers can provide context but cannot start a topic.
        row = self.db.execute("""SELECT m.ts,m.text,a.ts FROM chat_private_activity a
            JOIN messages m ON m.account=a.account AND m.target=a.target
            LEFT JOIN private_inbox_floor f ON f.account=a.account AND f.target=a.target
            WHERE a.account=? AND a.target=? AND a.state='ready' AND m.kind='private'
            AND a.ts>=coalesce(f.since,0) AND m.direction='incoming' AND m.sender_id=m.target
            ORDER BY m.ts DESC,m.rowid DESC LIMIT 1""",
            (account,target)).fetchone()
        return bool(row and row[0]==row[2] and not closes_topic(row[1]))

    def job(self, worker, kind, target, speaker, ident, text, spoken, reason, *, scheduled=False):
        scope = kind,target
        if kind=="private" and reason in ("idle","main-contact"):
            marker = self.topic_marker(worker.account,target)
        else:
            marker = self.marker(worker.account, kind, target, speaker if reason in ("direct","continue") else "")
        if reason=="direct":
            key = (kind,target,speaker)
            self.latest_direct.pop(key,None)
            self.latest_direct[key] = ident
            # Only the 32 queued jobs plus the running job can still need a marker.
            if len(self.latest_direct)>64:
                self.latest_direct.pop(next(iter(self.latest_direct)))
        return Job(worker.revision,worker.account,kind,target,speaker,ident,text,spoken,reason,
                   marker,self.handovers.get(scope,0),scheduled)

    def main_limit_reached(self, account, date, cap):
        confirmed = self.db.execute("SELECT confirmed FROM chat_topic_day WHERE account=? AND day=?",
                                    (account,date)).fetchone()
        return confirmed is not None and confirmed[0] >= cap

    def eligible(self, worker, job, rules, *, sealed=False):
        if self.handovers.get((job.kind,job.target),0) != job.manual:
            return False
        b = rules.get("behavior") or {}
        if job.reason=="direct" and (rules.get("splitReplies") or b.get("replyDelaySeconds") or b.get("continuousReply")):
            if not sealed and self.latest_direct.get((job.kind,job.target,job.sender))!=job.ident:
                return False
        elif job.kind=="private" and job.topic:
            if self.topic_marker(job.account,job.target) != job.marker:
                return False
        elif job.reason != "direct":
            speaker = job.sender if job.reason in ("direct","continue") else ""
            if self.marker(job.account,job.kind,job.target,speaker) != job.marker:
                return False
        if job.reason == "main-contact":
            today = day(time.time())
            if self.main_limit_reached(job.account,today,3 if job.scheduled else main_cap(job.account,today)):
                return False
        return True

    def reply_reason(self, worker, kind, target, sender, parts, mentioned, spoken, direct):
        key = kind,target,sender
        b = worker.config["rules"].get("behavior") or {}
        now = time.time()
        elsewhere = not mentioned and any(isinstance(p,dict) and p.get("type") in ("at","reply") for p in parts)
        if elsewhere:
            self.dialogues.pop(key,None)
            return None
        name = b.get("botName","").strip()
        named = name and worker.config["rules"]["trigger"] == "mention-or-wake-word" and name.casefold() in spoken.casefold()
        if direct or named:
            return "direct"
        if worker.config["rules"]["trigger"] == "manual":
            return None
        if b.get("continuousReply") and now-self.dialogues.get(key,0) < 300:
            return "continue"
        last = self.interjections.get((kind,target),0)
        if (kind != "group" or not b.get("smartGroup") or now-last < b.get("interjectInterval",180)
            or random.randrange(100) >= b.get("interjectChance",10)):
            return None
        count, people = self.db.execute("""SELECT COUNT(*),COUNT(DISTINCT sender_id) FROM messages
            WHERE account=? AND kind='group' AND target=? AND direction='incoming' AND ts>=? AND sender_id<>''""",
                                        (worker.account,target,now-90)).fetchone()
        if count >= 5 and people >= 2:
            self.interjections[kind,target] = now
            return "interject"
        return None

    def remember_dialogue(self, job):
        if job.sender and job.reason in ("direct","continue"):
            now = time.time()
            self.dialogues = {k:t for k,t in self.dialogues.items() if now-t <= 300}
            self.dialogues[job.kind,job.target,job.sender] = now

    def record_attempt(self, account, kind, target, now, close):
        self.db.execute("INSERT OR REPLACE INTO chat_topic_attempt VALUES(?,?,?,?)",(account,kind,target,int(now)))
        if close:
            date = day(now)
            self.db.execute("""INSERT INTO chat_topic_day VALUES(?,?,1,0,?) ON CONFLICT(account,day)
                            DO UPDATE SET attempts=attempts+1,last_attempt=excluded.last_attempt""",(account,date,int(now)))
            self.db.execute("DELETE FROM chat_topic_day WHERE account=? AND day<date(?, '-31 days')",(account,date))

    def configure_main_interval(self, account, rules):
        settings = rules.get("behavior") or {}
        target = settings.get("closeFriendQq")
        minutes = settings.get("closeFriendIntervalMinutes", 0)
        with self.db:
            if (not target or settings.get("closeFriendAccountId") != account or settings.get("closeFriendTimes")
                    or type(minutes) is not int or not 1 <= minutes <= 10080):
                self.db.execute("DELETE FROM chat_main_interval WHERE account=?", (account,))
                return
            self.db.execute("""INSERT INTO chat_main_interval VALUES(?,?,?,?)
                ON CONFLICT(account) DO UPDATE SET target=excluded.target,minutes=excluded.minutes,next_due=excluded.next_due
                WHERE target != excluded.target OR minutes != excluded.minutes""",
                            (account,target,minutes,math.ceil(time.time()) + minutes*60))

    def interval_topic(self, worker, target, minutes, now):
        row = self.db.execute("SELECT next_due FROM chat_main_interval WHERE account=? AND target=? AND minutes=?",
                              (worker.account,target,minutes)).fetchone()
        if not row or now < row[0]:
            return None
        period = minutes * 60
        # Advance past missed occurrences in one step. A restart after the due
        # time waits for the next occurrence, even inside the scheduling window.
        due = row[0] + int((now - row[0]) // period) * period
        send = (due >= self.enabled_at and now - due < 60 and day(due) == day(now) and not quiet_at(worker.config["rules"],due)
                and worker.authorized("private",target) and not self.main_limit_reached(worker.account,day(now),3))
        next_due = (math.ceil(now) if send else due) + period
        with self.db:
            changed = self.db.execute("""UPDATE chat_main_interval SET next_due=?
                WHERE account=? AND target=? AND minutes=? AND next_due=?""", (next_due,worker.account,target,minutes,row[0]))
            if not changed.rowcount or not send:
                return None
            self.record_attempt(worker.account,"private",target,now,True)
        return self.job(worker,"private",target,target,"","","","main-contact",scheduled=True)

    def scheduled_topic(self, worker, target, times, now):
        local = time.localtime(now)
        slot = time.strftime("%H:%M",local)
        if slot not in times or not worker.authorized("private",target):
            return None
        date = time.strftime("%Y-%m-%d",local)
        with self.db:
            if self.main_limit_reached(worker.account,date,3):
                return None
            # Claim before generation or dispatch: a restart or repeated local minute
            # must not retry a QQ delivery whose result may be unknown.
            claimed = self.db.execute("INSERT OR IGNORE INTO chat_scheduled_slot VALUES(?,?,?)",
                                      (worker.account,date,slot))
            if not claimed.rowcount:
                return None
            self.db.execute("DELETE FROM chat_scheduled_slot WHERE account=? AND day<date(?, '-31 days')",
                            (worker.account,date))
            self.record_attempt(worker.account,"private",target,now,True)
        return self.job(worker,"private",target,target,"","","","main-contact",scheduled=True)

    def topic(self, worker, now=None, roll=None):
        if not worker.config or worker.thinking or not worker.queue.empty():
            return None
        now = time.time() if now is None else now
        rules = worker.config["rules"]
        b = rules.get("behavior") or {}
        main = b.get("closeFriendQq","") if b.get("closeFriendAccountId") == worker.account else ""
        if rules["trigger"] == "manual" or quiet_at(rules, now):
            return None
        times = b.get("closeFriendTimes") or []
        minutes = b.get("closeFriendIntervalMinutes", 0)
        if main and times and rules.get("privateReplies"):
            job = self.scheduled_topic(worker,main,times,now)
            if job:
                return job
        if main and not times and type(minutes) is int and 1 <= minutes <= 10080 and rules.get("privateReplies"):
            job = self.interval_topic(worker,main,minutes,now)
            if job:
                return job
        delay = b.get("proactiveMinutes",30)*60
        date = day(now)
        if (main and not times and not minutes and rules.get("memory") and rules.get("privateReplies")
                and worker.authorized("private", main)):
            window = owner.window(self.db,worker.account,main,now,delay)
            if window and self.awaiting_reply(worker.account,main):
                # A human may have taken over after a reminder was booked.
                # Keep the appointment, but suppress casual follow-ups.
                state = owner.state(self.db,worker.account,main)
                if not (state and 0 < state["due"] <= now):
                    window = None
            if window:
                allow, ident = window
                record = self.db.execute("SELECT attempts,confirmed FROM chat_topic_day WHERE account=? AND day=?",
                                         (worker.account,date)).fetchone()
                if not record or (record[0] < owner.REVIEW_LIMIT and record[1] < main_cap(worker.account,date)):
                    with self.db:
                        owner.reserve(self.db,worker.account,main,now,ident)
                        self.record_attempt(worker.account,"private",main,now,True)
                    return self.job(worker,"private",main,main,"","","","main-contact")._replace(allow_contact=allow)
        if not (b.get("proactiveGroups") or b.get("proactiveFriends")):
            return None
        if now < (self.next_tick if self.next_tick is not None else self.enabled_at+delay):
            return None
        self.next_tick = now + delay
        candidates = []
        for kind,target in worker.allowed.intersection(worker.directory):
            if kind == "private" and target == main:
                continue
            if not worker.authorized(kind,target) or not rules.get("privateReplies" if kind == "private" else "groupReplies"):
                continue
            if not b.get("proactiveFriends" if kind == "private" else "proactiveGroups"):
                continue
            if kind == "private" and not self.private_topic_ready(worker.account,target):
                continue
            last, incoming, automatic = self.db.execute("""SELECT max(ts),max(CASE WHEN direction='incoming' THEN ts END),
                max(CASE WHEN automatic=1 THEN ts END)
                FROM messages WHERE account=? AND kind=? AND target=?""",(worker.account,kind,target)).fetchone()
            if kind == "private" and automatic and now-automatic < b.get("cooldownSeconds",0):
                continue
            prev = self.db.execute("SELECT ts FROM chat_topic_attempt WHERE account=? AND kind=? AND target=?",
                                   (worker.account,kind,target)).fetchone()
            if not incoming or now-max(last or self.enabled_at,prev[0] if prev else 0) < delay:
                continue
            candidates.append((prev[0] if prev else 0,last or 0,kind,target))
        if not candidates:
            return None
        _,_,kind,target = min(candidates)
        with self.db:
            if kind == "private":
                # Claim once per live turn, including a model's [SKIP]. A
                # review is distinct from a confirmed unanswered greeting.
                claimed = self.db.execute("""UPDATE chat_private_activity SET state='reviewed'
                    WHERE account=? AND target=? AND state='ready'""", (worker.account,target))
                if not claimed.rowcount:
                    return None
            self.record_attempt(worker.account,kind,target,now,False)
        return self.job(worker,kind,target,target if kind=="private" else "","","","", "idle")
