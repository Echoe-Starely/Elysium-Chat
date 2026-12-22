"""Account-scoped QQ requests, roster snapshots and attributed conversation records."""
import hashlib
from functools import wraps
import json
import re
import time
import uuid
from urllib.parse import parse_qs, urlsplit


def serialized_delivery(send):
    @wraps(send)
    async def locked(worker, *args, **kwargs):
        async with worker.delivery_lock:
            return await send(worker, *args, **kwargs)
    return locked


def qq(value):
    value = str(value)
    return value if re.fullmatch(r"[1-9][0-9]{0,19}", value) else ""


def page(items, offset, size):
    return {"items": items[offset:offset + size], "offset": offset, "total": len(items),
            "nextOffset": offset + size if offset + size < len(items) else None}


def card_link(value, group, depth=0):
    if depth > 12:
        return ""
    if isinstance(value, str):
        if depth == 0 and value.lstrip().startswith(("{", "[")) and len(value) <= 131072:
            try:
                return card_link(json.loads(value), group, depth + 1)
            except (ValueError, RecursionError):
                return ""
        if len(value) > 2048 or re.search(r"[\s\\\x00-\x1f]", value):
            return ""
        try:
            url = urlsplit(value)
            if url.username is not None or url.password is not None or url.port is not None:
                return ""
            if url.scheme == "https" and url.hostname in ("qm.qq.com", "qun.qq.com", "jq.qq.com"):
                return value
            query = parse_qs(url.query)
            if (url.scheme, url.netloc, url.path, query.get("uin"), query.get("card_type")) == (
                    "mqqapi", "card", "/show_pslcard", [group], ["group"]):
                return value
        except ValueError:
            pass
    if isinstance(value, (dict, list)):
        for item in value.values() if isinstance(value, dict) else value:
            link = card_link(item, group, depth + 1)
            if link:
                return link
    return ""


class Social:
    def __init__(self, worker, failure, terminal):
        self.worker, self.error, self.terminal = worker, failure, terminal
        self.db = worker.history.db
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS qq_requests(
              id TEXT PRIMARY KEY, account TEXT NOT NULL, kind TEXT NOT NULL, flag TEXT NOT NULL,
              person TEXT NOT NULL, group_id TEXT NOT NULL, comment TEXT NOT NULL, status TEXT NOT NULL,
              UNIQUE(account,kind,flag));
            CREATE TABLE IF NOT EXISTS qq_query_cursors(
              account TEXT NOT NULL, origin TEXT NOT NULL, requester TEXT NOT NULL, tool TEXT NOT NULL,
              detail TEXT NOT NULL, PRIMARY KEY(account,origin,requester,tool));
            CREATE TABLE IF NOT EXISTS qq_private_receipts(
              account TEXT NOT NULL, origin TEXT NOT NULL, requester TEXT NOT NULL, event TEXT NOT NULL,
              status TEXT NOT NULL, PRIMARY KEY(account,origin,requester,event));
            CREATE TABLE IF NOT EXISTS qq_expired_grants(
              account TEXT NOT NULL, kind TEXT NOT NULL, target TEXT NOT NULL,
              PRIMARY KEY(account,kind,target));
        """)
        if "qq_refs" not in {r["name"] for r in self.db.execute("PRAGMA table_info(messages)")}:
            self.db.execute("ALTER TABLE messages ADD COLUMN qq_refs TEXT")
        self.grant_account, self.expired = None, set()

    def bind_references(self, account, kind, target, event_id, parts):
        refs = []
        for part in parts[:100]:
            if not isinstance(part,dict) or not isinstance(part.get("data"),dict):
                continue
            if part.get("type") == "at":
                person = qq(part["data"].get("qq"))
                if person:
                    refs.append({"subject":"mentioned","id":person,"evidence":"qq_mention"})
            elif part.get("type") == "reply":
                ident = str(part["data"].get("id",""))
                row = self.db.execute("""SELECT sender_id FROM messages WHERE account=? AND kind=? AND target=? AND id=?
                        ORDER BY rowid DESC LIMIT 1""",(account,kind,target,ident)).fetchone()
                if row and qq(row[0]):
                    refs.append({"subject":"quoted","id":row[0],"evidence":"quoted_sender","messageId":ident})
        if refs:
            with self.db:
                if kind=="private":
                    quoted = next((r["messageId"] for r in refs if r["subject"]=="quoted"),"")
                    self.db.execute("""UPDATE owner_messages SET quoted=? WHERE account=? AND target=?
                                    AND direction='incoming' AND id=?""",(quoted,account,target,event_id))
                self.db.execute("UPDATE messages SET qq_refs=? WHERE account=? AND kind=? AND target=? AND id=? AND direction='incoming'",
                                (json.dumps(refs),account,kind,target,event_id))

    def expired_grants(self, account):
        if account != self.grant_account:
            self.expired = {tuple(row) for row in self.db.execute(
                "SELECT kind,target FROM qq_expired_grants WHERE account=?", (account,))}
            self.grant_account = account
        return self.expired

    def departed(self, account, scopes):
        if not account or self.worker.bound != account:
            return
        expired = self.expired_grants(account)
        removed = (set(scopes) & self.worker.allowed) - expired
        if not removed:
            return
        self.worker.pause()
        with self.db:
            for kind, target in removed:
                if kind == "private":
                    self.worker.forget_owner(account,target)
            self.db.executemany("INSERT OR IGNORE INTO qq_expired_grants VALUES(?,?,?)",
                                [(account,*scope) for scope in removed])
        expired.update(removed)
        self.worker.log("已离开的好友或群需要重新授权。")

    async def confirm_grants(self):
        account = self.worker.bound
        await self.checked_identity(account)
        expired = self.expired_grants(account)
        active = expired & self.worker.allowed & self.worker.directory.keys()
        with self.db:
            self.db.executemany("DELETE FROM qq_expired_grants WHERE account=? AND kind=? AND target=?",
                                [(account,*scope) for scope in active])
        expired.difference_update(active)

    def notice(self, event):
        account = self.worker.account
        if (not account or qq(event.get("self_id")) != account or event.get("notice_type") != "group_decrease"
                or qq(event.get("user_id")) != account):
            return
        scope = ("group",qq(event.get("group_id")))
        self.departed(account,[scope])
        self.worker.directory.pop(scope,None)

    def receive(self, event):
        account = self.worker.account
        if not account or qq(event.get("self_id")) != account:
            return
        kind = event.get("request_type")
        person = qq(event.get("user_id"))
        group = qq(event.get("group_id")) if kind == "group" else ""
        flag = event.get("flag")
        if (kind not in ("group", "friend") or not person or
                kind == "group" and (not group or event.get("sub_type") != "invite") or
                not isinstance(flag, (int, str)) or not 1 <= len(str(flag)) <= 512):
            return
        with self.db:
            added = self.db.execute("INSERT OR IGNORE INTO qq_requests VALUES(?,?,?,?,?,?,?,?)",
                                    (uuid.uuid4().hex, account, kind, str(flag), person, group,
                                     str(event.get("comment") or "")[:300], "pending")).rowcount
            self.db.execute("""DELETE FROM qq_requests WHERE account=? AND rowid NOT IN
                              (SELECT rowid FROM qq_requests WHERE account=? ORDER BY rowid DESC LIMIT 256)""",
                            (account, account))
        if added:
            self.worker.log("收到好友申请或入群邀请，请在联系人页处理。")

    def check(self, account, scope=None):
        if not account or account != self.worker.account:
            raise self.error(409, "qq_account_changed", "QQ 账号已变化，请刷新联系人。")
        if scope and not self.worker.authorized(*scope):
            raise self.error(403, "target_not_allowed", "请先为当前账号授权这个会话。")

    async def checked_identity(self, account, scope=None):
        self.check(account, scope)
        if (await self.worker.identity())[0] != account:
            self.worker.disconnect()
            raise self.error(409, "qq_account_changed", "QQ 登录身份已变化。")
        self.check(account, scope)

    def bad(self):
        return self.error(422, "invalid_social_request", "申请、群号或查询参数无效。")

    def pending(self, account):
        rows = self.db.execute("""SELECT id,kind,person AS userId,group_id AS groupId,comment,status FROM qq_requests
                               WHERE account=? AND status IN ('pending','unconfirmed') ORDER BY rowid DESC LIMIT 100""", (account,))
        return {"items": [dict(row) for row in rows]}

    async def resolve(self, account, ident, approve):
        if not isinstance(ident, str) or not re.fullmatch("[0-9a-f]{32}", ident) or type(approve) is not bool:
            raise self.bad()
        await self.checked_identity(account)
        with self.db:
            row = self.db.execute("SELECT * FROM qq_requests WHERE account=? AND id=? AND status='pending'",
                                  (account, ident)).fetchone()
            if row is None:
                raise self.error(409, "request_consumed", "申请已提交或已处理，请刷新列表。")
            self.db.execute("UPDATE qq_requests SET status='unconfirmed' WHERE id=?", (ident,))
        friend = row["kind"] == "friend"
        args = {"flag":row["flag"], "approve":approve, **({"remark":""} if friend else {"sub_type":"invite"})}
        try:
            await self.worker.bot.call("set_friend_add_request" if friend else "set_group_add_request", args)
        except self.error:
            raise self.error(502, "request_unconfirmed", "QQ 处理结果尚未确认，请到 QQ 核对。") from None
        with self.db:
            self.db.execute("UPDATE qq_requests SET status='handled' WHERE id=?", (ident,))
        await self.checked_identity(account)
        self.worker.log("QQ 已确认处理好友申请或入群邀请。")
        return self.pending(account)

    async def members(self, account, group, query, offset, size):
        scope = ("group", group)
        await self.checked_identity(account, scope)
        rows = await self.worker.bot.call("get_group_member_list", {"group_id":group, "no_cache":True})
        await self.checked_identity(account, scope)
        if not isinstance(rows, list):
            raise self.error(502, "qq_roster_unavailable", "QQ 没有返回群成员列表。")
        result = {}
        for row in rows[:10000]:
            if not isinstance(row, dict) or not qq(row.get("user_id")) or (
                    row.get("group_id") is not None and qq(row["group_id"]) != group):
                continue
            person = qq(row["user_id"])
            result[person] = {"id":person, "nickname":str(row.get("nickname") or "")[:100],
                              "card":str(row.get("card") or "")[:100], "role":str(row.get("role") or "")[:16]}
        members = sorted(result.values(), key=lambda item: (len(item["id"]), item["id"]))
        fingerprint = hashlib.sha256(json.dumps(members, ensure_ascii=False).encode()).hexdigest()[:16]
        if query:
            members = [member for member in members if query.casefold() in
                       " ".join(member[key] for key in ("id","nickname","card")).casefold()]
        return {**page(members,offset,size), "sourceSession":"group:" + group, "evidence":"current_membership",
                "partial":len(rows)>10000, "version":fingerprint}

    def records(self, account, scopes, query, person, offset, size, *, include_memory=False, exclude=(), since=0, until=None):
        allowed = set(scopes)
        if not allowed:
            return page([],offset,size)
        for scope in allowed:
            self.check(account, scope)
        until = 4294967295 if until is None else until
        rows = self.db.execute("""SELECT kind,target,id,sender,sender_id,text,ts,direction FROM messages
                                WHERE account=? AND ts BETWEEN ? AND ? AND instr(lower(text),lower(?))>0
                                ORDER BY ts DESC,rowid DESC""", (account,since,until,query))
        results = []
        for row in rows:
            if (row["kind"],row["target"]) not in allowed:
                continue
            if row["direction"] == "incoming" and (row["kind"],row["target"],row["id"]) == exclude:
                continue
            author = (account if row["direction"] == "outgoing" else qq(row["sender_id"]) or
                      (row["target"] if row["kind"] == "private" else ""))
            if person and author != person:
                continue
            results.append({"sourceSession":row["kind"] + ":" + row["target"], "messageId":row["id"],
                            "personId":author, "displayName":row["sender"], "direction":row["direction"],
                            "time":row["ts"], "text":row["text"][:1000],
                            "truncated":len(row["text"])>1000, "recordType":"original_message", "timeBasis":"message_time"})
        if include_memory:
            historical = self.db.execute("""SELECT m.* FROM chat_turn_memory m WHERE m.account=?
                AND m.ts BETWEEN ? AND ? AND (instr(lower(m.request),lower(?))>0 OR instr(lower(m.reply),lower(?))>0)
                AND NOT EXISTS(SELECT 1 FROM messages p WHERE p.account=m.account AND p.kind=m.kind AND p.target=m.target
                               AND p.direction='incoming' AND p.id=m.trigger) ORDER BY m.ts DESC""",(account,since,until,query,query))
            for row in historical:
                if (row["kind"],row["target"]) not in allowed or person and row["speaker"] != person:
                    continue
                results.append({"sourceSession":row["kind"]+":"+row["target"],"recordType":"remembered_exchange",
                                "personId":row["speaker"],"request":row["request"][:700],"assistantReply":row["reply"][:700],
                                "isVerbatim":False,"time":row["ts"],"timeBasis":"turn_saved_at",
                                "truncated":len(row["request"])>700 or len(row["reply"])>700})
            results.sort(key=lambda row:row["time"],reverse=True)
        return page(results,offset,size)

    async def action(self, body):
        account = qq(body.get("accountId"))
        self.check(account)
        op = body.get("op")
        if op == "pending":
            await self.checked_identity(account)
            return self.pending(account)
        if op == "resolve":
            return await self.resolve(account,body.get("id"),body.get("approve"))
        if op == "clear":
            all_sessions = body.get("scope") == "account"
            kind, target = body.get("kind"), qq(body.get("targetId"))
            if body.get("confirmAccount") != account or not all_sessions and not (
                    body.get("scope") == "session" and kind in ("group","private") and target):
                raise self.bad()
            scope = None if all_sessions else (kind,target)
            await self.checked_identity(account,scope)
            self.worker.pause()
            async with self.worker.delivery_lock:
                self.check(account,scope)
                if self.worker.config:
                    raise self.error(409, "settings_changed", "自动回复已再次开启，请刷新后重试。")
                where = "account=?" + ("" if all_sessions else " AND kind=? AND target=?")
                args = (account,) if all_sessions else (account,kind,target)
                with self.db:
                    removed = self.db.execute("DELETE FROM messages WHERE " + where,args).rowcount
                    if self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_turn_memory'").fetchone():
                        self.db.execute("DELETE FROM chat_turn_memory WHERE " + where,args)
                    if all_sessions or kind == "private":
                        self.worker.forget_owner(account,None if all_sessions else target)
                    # A search cursor may reference this session from another one.
                    self.db.execute("DELETE FROM qq_query_cursors WHERE account=?",(account,))
                self.worker.logs.clear()
                self.worker.log("已清除所选范围的会话记录，自动回复已暂停。")
                return {"removed":removed}
        group = qq(body.get("groupId"))
        if op == "group-card" and group:
            await self.checked_identity(account)
            card = await self.worker.bot.call("ArkShareGroup", {"group_id":group})
            await self.checked_identity(account)
            url = card_link(card,group)
            if not url:
                raise self.error(422, "qq_card_unavailable", "QQ 未返回可读取的群卡片，可以在手机 QQ 搜索该群号。")
            return {"id":group,"url":url}
        query, offset = body.get("query",""), body.get("offset",0)
        if not isinstance(query,str) or len(query)>128 or type(offset) is not int or not 0 <= offset <= 10000:
            raise self.bad()
        if op == "members" and group:
            return await self.members(account,group,query.strip(),offset,25)
        target, kind = qq(body.get("targetId")), body.get("kind")
        if op == "history" and target and kind in ("group","private"):
            await self.checked_identity(account,(kind,target))
            person = body.get("personId","")
            if person and not qq(person):
                raise self.bad()
            return self.records(account,[(kind,target)],query.strip(),person,offset,15)
        raise self.bad()


def schema(name, description, properties):
    return {"type":"function","function":{"name":name,"description":description,"parameters":{
        "type":"object","properties":properties,"additionalProperties":False}}}


def private_requested(text):
    if any(word in text for word in ('"', "“", "”", "「", "」", "`", "他说", "她说", "不要私", "不用私",
                                      "别私", "不想私", "不要单独", "别单独")):
        return False
    return bool(re.search(r"单独(?:发给|告诉)我|私下告诉我|(?:私聊|私信|私发|悄悄)(?:里)?(?:告诉我|给我|发我|发给我|跟我说|和我说|找我|我)",text))


class QueryTools:
    def __init__(self, service, config, account, kind, target, sender, event, text, can_send):
        self.s = service
        self.w = service.worker
        self.account, self.origin, self.sender = account, (kind,target), sender
        self.event, self.text, self.can_send = event,text,can_send
        self.revision = self.w.revision
        behavior = config["rules"].get("behavior") or {}
        self.owner = bool(qq(sender) and behavior.get("closeFriendQq") == sender
                          and behavior.get("closeFriendAccountId") == account and self.w.authorized("private",sender))
        self.memory = config["rules"].get("memory")
        self.private = (kind == "group" and self.owner and event and private_requested(text)
                        and config["rules"].get("privateReplies"))
        self.key = (account, ":".join(self.origin), sender)
        self.previous = {}
        self.definitions = []
        self.followup = bool(len(text)<=160 and re.search(r"下一页|下页|继续(?:查|列|看|读)?|再列一些|接着|还有谁|刚才(?:查|找|说)的",text))
        if re.search(r"算了|别查|不用查|别发|不用发|不问了|换个话题",text):
            with self.s.db:
                if kind=="private":
                    self.s.db.execute("DELETE FROM qq_query_cursors WHERE account=? AND requester=?",(account,sender))
                else:
                    self.s.db.execute("DELETE FROM qq_query_cursors WHERE account=? AND origin=? AND requester=?",self.key)
            return
        if self.followup:
            rows = self.s.db.execute("""SELECT origin,tool,detail FROM qq_query_cursors
                                  WHERE account=? AND requester=? ORDER BY rowid DESC""",(account,sender))
            for origin,name,detail in rows:
                inherited = self.owner and kind=="private" and origin.startswith("group:") and self.w.authorized("group",origin[6:])
                data = json.loads(detail)
                if (origin == self.key[1] or inherited) and name not in self.previous and 0<=int(time.time())-data.get("at",0)<=3600:
                    self.previous[name] = data
        info = {"type":"string","maxLength":128}
        opts = {"sourceSession":{**info, "description":"来源会话，例如 group:123456。省略时取当前会话。"},
                "offset":{"type":"integer","minimum":0,"maximum":10000}}
        if self.owner and (self.followup or re.search(r"群|成员|名册|群号|群友|名单",text)):
            self.definitions.append(schema("get_group_members","读取已授权来源群的实际成员，返回名片、账号、来源与分页范围。", {**opts,"query":info}))
        if self.followup or re.search(r"是谁|谁是|叫什么|账号|帐号|群名片|昵称|群友|QQ|qq",text):
            self.definitions.append(schema("get_chat_identity","从 QQ 事件、实际名册或历史发言核对身份，同名返回多位候选。", {
                **opts,"query":info,"subject":{"type":"string","enum":["speaker","bot","mentioned","quoted","named"]}}))
        if self.memory and (self.followup or re.search(r"以前|之前|先前|上次|原话|说过|聊过|提过|历史|记忆|记得|回忆|记录|曾经",text)):
            self.definitions.append(schema("recall_account_memory","按授权来源、发言者与主题检索已记录的历史消息，包含作者与时间。",{
                **opts,"personId":{"type":"string","description":"按 QQ 号限定原始发言者"},"query":info,
                "exactOnly":{"type":"boolean","description":"仅返回有单条消息凭据的已保存原文"},
                "since":{"type":"integer","description":"开始时间的 Unix 秒数"},"until":{"type":"integer","description":"结束时间的 Unix 秒数"}}))
        if self.private:
            self.definitions.append(schema("reply_in_private","将本轮最终答复发送至实际请求者已授权的本人私聊。",{
                "text":{"type":"string","maxLength":4000},
                "groupReply":{"type":"string","maxLength":2000,"description":"可选的群内回应。"}}))

    def current(self):
        self.s.check(self.account,self.origin)
        if self.w.revision != self.revision or not self.can_send():
            raise self.s.error(409,"session_changed","回复状态已变化，本次查询已停止。")

    def source(self, raw, for_members=False, for_identity=False):
        names = {}
        for key, row in self.w.directory.items():
            if key[0] == "group" and len(row["name"]) >= 2 and row["name"] in self.text:
                names.setdefault(row["name"], []).append(key)
        group_ids = set(re.findall(r"(?:群号|群|group)\s*[为是:：]?\s*([0-9]+)|([0-9]+)\s*群",self.text,re.I))
        numbered = {("group",a or b) for a,b in group_ids}
        specified = set(numbered)
        for choices in names.values():
            if len(choices)>1 and not numbered.intersection(choices):
                raise self.s.error(422,"ambiguous_group","同名群需要群号区分。")
            specified.update(choices if len(choices)==1 else numbered.intersection(choices))
        if any(not self.w.authorized(*scope) for scope in specified):
            raise self.s.error(403,"query_scope_denied","指定的群未授权。")
        if self.origin[0] == "group" and specified - {self.origin}:
            raise self.s.error(403,"query_scope_denied","请在指定群或已授权的本人私聊中查询。")
        if not raw:
            if specified:
                if (for_members or for_identity) and self.origin[0] == "private" and not self.owner:
                    raise self.s.error(403,"query_scope_denied","只能查看本会话的身份资料。")
                return sorted(specified)
            if for_members and self.origin[0] == "private":
                if self.owner and re.search(r"(?:所有|全部|每个)(?:已授权的?|的)?群", self.text):
                    return sorted(key for key in self.w.allowed if key[0]=="group" and self.w.authorized(*key))
                raise self.s.error(422,"group_required","请指定一个已授权的群。")
            if not for_members and not for_identity and self.origin[0] == "private":
                return [self.origin] + [s for s in sorted(self.w.allowed) if s[0]=="group" and self.w.authorized(*s)]
            return [self.origin]
        parts = raw.split(":",1) if isinstance(raw,str) else []
        if len(parts)!=2 or not qq(parts[1]) or parts[0] not in ("group","private"):
            raise self.s.bad()
        scope = tuple(parts)
        self.s.check(self.account,scope)
        if specified and scope not in specified:
            raise self.s.error(403,"query_scope_denied","查询来源与当前消息指定的群不一致。")
        if scope == self.origin:
            return [scope]
        explicit = scope in specified or bool(re.search(r"(?<![0-9])"+scope[1]+r"(?![0-9])",self.text))
        continued = self.followup and any(v.get("source") == raw for v in self.previous.values())
        if (self.origin[0] != "private" or scope[0] != "group"
                or not (explicit or continued) or ((for_members or for_identity) and not self.owner)):
            raise self.s.error(403,"query_scope_denied","本次请求不能读取指定会话的资料。")
        return [scope]

    def remember(self,name,source,query,person,result,filters):
        info = json.dumps({"source":source,"query":query,"person":person,"next":result.get("nextOffset"),
                           "version":result.get("version"),"sources":result.get("sourceSessions",[]),"at":int(time.time()),
                           "filters":filters})
        with self.s.db:
            self.s.db.execute("INSERT OR REPLACE INTO qq_query_cursors VALUES(?,?,?,?,?)", (*self.key,name,info))
            self.s.db.execute("""DELETE FROM qq_query_cursors WHERE account=? AND rowid NOT IN
                             (SELECT rowid FROM qq_query_cursors WHERE account=? ORDER BY rowid DESC LIMIT 256)""",
                              (self.account,self.account))

    async def invoke(self,name,args):
        self.current()
        if not isinstance(args,dict) or not any(t["function"]["name"]==name for t in self.definitions):
            raise self.s.bad()
        if name == "reply_in_private":
            text, public = args.get("text"), args.get("groupReply","")
            if (set(args)-{"text","groupReply"} or not isinstance(text,str) or not 0<len(text.strip())<=4000
                    or not isinstance(public,str) or len(public)>2000 or re.search(r"\d{5,}|\{\{", public)
                    or re.search(r"</?[|｜]{1,2}DSML",text+public)):
                raise self.s.bad()
            self.s.check(self.account,("private",self.sender))
            key = (*self.key,self.event)
            with self.s.db:
                inserted = self.s.db.execute("INSERT OR IGNORE INTO qq_private_receipts VALUES(?,?,?,?,'submitted')",key)
                if not inserted.rowcount:
                    raise self.s.error(409,"already_submitted","这次私聊投递已提交，请核对会话。")
                self.s.db.execute("""DELETE FROM qq_private_receipts WHERE account=? AND rowid NOT IN
                                 (SELECT rowid FROM qq_private_receipts WHERE account=? ORDER BY rowid DESC LIMIT 2048)""",
                                  (self.account,self.account))
            # send revalidates identity, revision and this particular private conversation before dispatch.
            await self.w.send("private",self.sender,args["text"].strip(),self.revision,automatic=True,
                              guard=lambda: self.can_send() and self.w.authorized(*self.origin))
            with self.s.db:
                self.s.db.execute("UPDATE qq_private_receipts SET status='confirmed' WHERE account=? AND origin=? AND requester=? AND event=?",key)
            return self.s.terminal(public.strip())
        prior = self.previous.get(name,{}) if self.followup else {}
        if int(time.time()) - prior.get("at",0) > 3600:
            prior = {}
        query = args.get("query",prior.get("query",""))
        source = args.get("sourceSession",prior.get("source",""))
        person = args.get("personId",prior.get("person",""))
        keys = ("since","until","exactOnly") if name == "recall_account_memory" else ("subject",) if name=="get_chat_identity" else ()
        filters = {key:args.get(key,prior.get("filters",{}).get(key)) for key in keys if key in args or key in prior.get("filters",{})}
        next_page = bool(prior and all(actual == prior.get(field, "") for field,actual in (
            ("source",source),("person",person),("query",query))) and filters == prior.get("filters",{}))
        offset = args.get("offset",prior.get("next",0) if next_page else 0)
        if offset is None and next_page:
            return {"items":[],"nextOffset":None,"status":"end"}
        allowed = {"query","sourceSession","offset"}
        if name == "get_chat_identity":
            allowed.add("subject")
        if name == "recall_account_memory":
            allowed.update(("personId","exactOnly","since","until"))
        if (set(args)-allowed or not isinstance(query,str) or len(query)>128
                or type(offset) is not int or not 0<=offset<=10000 or (person and not qq(person))):
            raise self.s.bad()
        members = name == "get_group_members"
        identity = name == "get_chat_identity"
        if members and next_page and not source and prior.get("sources"):
            scopes = [tuple(s.split(":",1)) for s in prior["sources"]]
            if not self.owner or self.origin[0] != "private":
                raise self.s.bad()
            for scope in scopes:
                self.s.check(self.account,scope)
        else:
            scopes = self.source(source,members,identity)
        if members:
            if not scopes or any(scope[0] != "group" for scope in scopes):
                raise self.s.bad()
            if len(scopes)>8:
                raise self.s.error(422,"group_scope_limit","一次可查八个群，请指定本次要查的群。")
            result = await self.roster_page(scopes,query,offset)
            if offset and prior.get("version") and prior["version"] != result["version"]:
                result = await self.roster_page(scopes,query,0)
                result["status"] = "membership_changed_page_restarted"
            source = ":".join(scopes[0]) if len(scopes)==1 else ""
        elif identity:
            subject = filters.get("subject","named" if query else "speaker")
            if subject != "named":
                if subject == "bot":
                    return {"items":[{"id":self.account,"nickname":self.w.name,"evidence":"logged_in_account"}]}
                if subject == "speaker":
                    return {"items":[{"id":self.sender,"sourceSession":self.key[1],"evidence":"event_sender"}]}
                if subject not in ("mentioned","quoted"):
                    raise self.s.bad()
                row = self.s.db.execute("""SELECT qq_refs FROM messages WHERE account=? AND kind=? AND target=? AND
                    direction='incoming' AND sender_id=? AND id=?""",(self.account,*self.origin,self.sender,self.event)).fetchone()
                refs = json.loads(row[0]) if row and row[0] else []
                matches = [ref for ref in refs if ref["subject"] == subject]
                return {"items":matches,"ambiguous":len({r["id"] for r in matches})>1}
            exact = (query or self.sender).strip()
            found = []
            for scope in scopes:
                if scope[0] == "group" and self.owner:
                    data = await self.s.members(self.account,scope[1],exact,0,10000)
                    for row in data["items"]:
                        if exact.casefold() in (v.casefold() for v in (row["id"],row["card"],row["nickname"])):
                            found.append({**row,"sourceSession":data["sourceSession"],"evidence":data["evidence"]})
                elif scope[0] == "private":
                    item = self.w.directory.get(scope,{})
                    if exact in (scope[1],item.get("name")):
                        found.append({"id":scope[1],"nickname":item["name"],"sourceSession":":".join(scope),
                                      "evidence":"friend_directory"})
                observed = self.s.db.execute("""SELECT DISTINCT sender_id,sender FROM messages WHERE account=? AND kind=? AND
                        target=? AND direction='incoming' AND (sender_id=? OR lower(sender)=lower(?)) AND sender_id!=''
                        ORDER BY sender_id,sender""",(self.account,*scope,exact,exact))
                found.extend({"id":row[0],"nickname":row[1],"sourceSession":":".join(scope),
                              "evidence":"observed_sender"} for row in observed)
            result = {**page(found,offset,20),"ambiguous":len({item["id"] for item in found})>1}
        else:
            # Without an explicit source, a private requester can recall only their own public contributions.
            exact = filters.get("exactOnly",False)
            since, until = filters.get("since",0), filters.get("until",4294967295)
            if type(exact) is not bool or type(since) is not int or type(until) is not int or not 0<=since<=until<=4294967295:
                raise self.s.bad()
            bounds = dict(include_memory=not exact,exclude=(*self.origin,self.event),since=since,until=until)
            if (self.owner and self.memory and self.origin==("private",self.sender) and scopes[0]==self.origin
                    and self.s.db.execute("""SELECT 1 FROM owner_state WHERE account=? AND target=?
                                          AND active AND archival""",(self.account,self.sender)).fetchone()):
                # A primary private conversation has its own chronology. Explicit
                # group queries continue through the ordinary grant checks.
                result = self.archive_page(query,person,since,until,offset)
                self.current()
                self.remember(name,source,query,person,result,filters)
                return result
            local = self.s.records(self.account,[scopes[0]],query,person,0,4000,**bounds) if len(scopes)>1 and scopes[0]==self.origin else None
            if local is not None:
                if not person or person == self.sender:
                    local["items"].extend(self.s.records(self.account,scopes[1:],query,self.sender,0,4000,**bounds)["items"])
                local["items"].sort(key=lambda item:item["time"],reverse=True)
                result = page(local["items"],offset,8)
            else:
                if scopes[0]!=self.origin and not self.owner:
                    if person and person!=self.sender:
                        raise self.s.error(403,"query_scope_denied","只能跨群查找本人已发的消息。")
                    person = self.sender
                result = self.s.records(self.account,scopes,query,person,offset,8,**bounds)
        self.current()
        self.remember(name,source,query,person,result,filters)
        return result

    def archive_page(self,query,person,since,until,offset):
        edge = self.s.db.execute("""SELECT ts,seq FROM owner_messages WHERE account=? AND target=?
                                 AND direction='incoming' AND id=?""",(self.account,self.sender,self.event)).fetchone()
        if not edge or person and person not in (self.sender,self.account):
            return page([],offset,8)
        sql = """SELECT * FROM owner_messages WHERE account=? AND target=? AND ts BETWEEN ? AND ?
                 AND (ts,seq)<(?,?) AND instr(lower(text),lower(?))>0"""
        args = (self.account,self.sender,since,until,*edge,query)
        if person:
            sql += " AND direction=?"
            args += ("incoming" if person==self.sender else "outgoing",)
        rows = self.s.db.execute(sql+" ORDER BY ts DESC,seq DESC LIMIT 9 OFFSET ?",(*args,offset)).fetchall()
        items = []
        for row in rows[:8]:
            incoming = row["direction"]=="incoming"
            text = row["text"]
            start = max(0,text.casefold().find(query.casefold())-200)
            items.append(dict(sourceSession=self.key[1],messageId=row["id"],direction=row["direction"],
                              personId=self.sender if incoming else self.account,displayName="主号" if incoming else "我",
                              time=row["ts"],text=text[start:start+1000],truncated=len(text)>1000,
                              recordType="corrected_memory" if row["original"] is not None else "original_message",
                              timeBasis="message_time"))
        return {"items":items,"nextOffset":offset+8 if len(rows)>8 else None}

    async def roster_page(self, scopes, query, offset):
        rows, versions, total, partial = [], [], 0, False
        for scope in scopes:
            self.current()
            result = await self.s.members(self.account,scope[1],query,max(0,offset-total),20-len(rows))
            rows.extend(dict(row,sourceSession=result["sourceSession"]) for row in result["items"])
            total += result["total"]
            partial |= result["partial"]
            versions.append(result["sourceSession"]+":"+result["version"])
        return {"items":rows,"total":total,"offset":offset,"nextOffset":offset+len(rows) if offset+len(rows)<total else None,
                "partial":partial,"sourceSessions":[":".join(s) for s in scopes],"evidence":"current_membership",
                "version":hashlib.sha256("|".join(versions).encode()).hexdigest()[:16]}


def build_tools(worker,config,account,kind,target,can_send,*,sender,event_id):
    if not qq(sender) or not event_id or not worker.authorized(kind,target):
        return None
    row = worker.history.db.execute("""SELECT segments FROM messages WHERE account=? AND kind=? AND target=? AND
                                     direction='incoming' AND sender_id=? AND id=?""",
                                   (account,kind,target,sender,event_id)).fetchone()
    if not row:
        return None
    parts = json.loads(row[0] or "[]")
    text = "".join(p["text"] for p in parts if p.get("type")=="text" and not p["text"].startswith(("［回复","［@")))
    tools = QueryTools(worker.social,config,account,kind,target,sender,event_id,text,can_send)
    return tools if tools.definitions else None
