"""Native terminal media selection and the host's read-only clock."""
import datetime
import json
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


# Only a standalone request authorizes correcting a numeric answer. A reference to "几点"
# inside a calculation, comparison, translation or another person's words does not.
DIRECT_CLOCK = re.compile(
    r"\s*(?:请问|请告诉我|告诉我|你知道|麻烦报一下)?[，,\s]*"
    r"(?:(?:现在|当前|此刻|今天|是|的|系统|设备|当地|北京|上海|东京|日本|纽约|伦敦|UTC|时间)\s*)*"
    r"(?:几点(?:钟)?|几时|什么时间|时间|几号|日期|星期几|周几|报(?:个|一下)?时)[了啊呀呢吗么?？!！。\s]*"
    r"|\s*(?:what time is it(?: now)?|what(?:'s| is) the (?:current |local )?time|what day is it"
    r"|what(?:'s| is) today.s date)\s*[?!.]*\s*", re.I)


def schema(name, description, properties, required=()):
    return {"type":"function", "function":{"name":name, "description":description,
            "parameters":{"type":"object","properties":properties,"required":list(required),"additionalProperties":False}}}


def host_clock_message(zone=None):
    now = datetime.datetime.now().astimezone()
    record = {"source": "Elysium OS 系统时钟", "localTime": now.isoformat(timespec="seconds"),
              "weekday": "星期" + "一二三四五六日"[now.weekday()]}
    if zone:
        try:
            requested = now.astimezone(ZoneInfo(zone))
        except ZoneInfoNotFoundError:
            pass  # The local reading still has the OS-configured numeric UTC offset.
        else:
            record["requestedTimezone"] = zone
            record["requestedTime"] = requested.isoformat(timespec="seconds")
    return {"role": "user", "content": json.dumps(record, ensure_ascii=False)}


class TurnTools:
    def __init__(self, account, catalog, social, web):
        self.account, self.catalog, self.social, self.web = account, catalog, social, web
        self.attachments = []
        self.allow_silence = False
        self.definitions = list(social.definitions) if social else []
        self.terminal = {"send_chat_media", "reply_in_private"}
        self.clock_zone = None
        self.clock_question = None
        self.direct_clock = False
        self.clock_used = False
        self.requested_tool = None
        if catalog:
            self.definitions.append(schema("send_chat_media",
                "为当前会话选择最多两份素材。QQ 会在选图后确认发送。目录元数据由用户填写：" +
                json.dumps(list(catalog.values()), ensure_ascii=False, separators=(",",":")),
                {"media":{"type":"array","description":"所选素材 ID。无需附图时使用空数组，reply 可单独发送。",
                          "maxItems":2,"uniqueItems":True,"items":{"type":"string","enum":list(catalog)}},
                 "reply":{"type":"string","maxLength":4000},"addressed":{"type":"boolean"}}, ("media","reply")))

    def prepare(self, messages, tools_enabled):
        content = next((m.get("content") for m in reversed(messages) if m.get("role") == "user"), "")
        if isinstance(content, list):
            content = " ".join(p["text"] for p in content if p.get("type") == "text" and isinstance(p.get("text"),str))
        if not isinstance(content, str):
            return
        if content.startswith('{"event"') and "\n" in content:
            content = content.split("\n",1)[1]
        if len(content)>160 or re.search(r"https?://|翻译|[他她]说|昨天|明天|刚才|以前|开会|提醒|多久|时差|分别|顺便|天气|新闻|行情",content):
            return
        for question, pattern in (
                ("weekday",r"星期几|周几|what day"),
                ("date",r"今天.{0,3}(?:几号|日期)|现在.{0,3}日期|today.s date"),
                ("time",r"现在.{0,8}(?:几点|几时|时间)|几点了|^几点[了啊呀呢吗?？\s]*$|报时|报个时|当前时间|what time|current time")):
            if re.search(pattern, content, re.I):
                self.clock_question = question
                break
        if self.clock_question:
            self.direct_clock = bool(DIRECT_CLOCK.fullmatch(content))
            for label, zone in (("北京","Asia/Shanghai"), ("上海","Asia/Shanghai"), ("东京","Asia/Tokyo"), ("日本","Asia/Tokyo"),
                                ("纽约","America/New_York"), ("伦敦","Europe/London"), ("UTC","UTC")):
                if label.casefold() in content.casefold():
                    self.clock_zone = zone
                    break
            if tools_enabled:
                self.definitions.append(schema("get_current_time", "读取主机当前日期、星期和时间，返回精确数值及可在回答中使用的实时占位符。",
                                               {"timezone":{"type":"string","maxLength":80}}))

    def check_media_request(self, originals):
        if not self.catalog or not originals:
            return
        text = originals[0]
        retry = text.strip(" ，。！？!?~～♪\n\t") in (
            "试试看", "试试", "试一下", "再试试", "再试试看", "那试试看", "你试试看", "试试看呢", "能发吗", "发一下", "发吧")
        if retry and len(originals) > 1:
            text = originals[1]
        if (len(text) <= 500 and not re.search(r"https?://|```|[他她]说|翻译|不要发|不用发|别发|不想发|不许发|不准发|无法发送|发送失败", text)
                and re.search(r"图片|照片|表情|三视图|参考图|发图|发张|发一张", text)
                and re.search(r"发|给我|给大家|来一张|来个|来一个|来张", text)):
            self.requested_tool = "send_chat_media"

    def clock(self, zone):
        try:
            return datetime.datetime.now(ZoneInfo(zone)) if zone else datetime.datetime.now().astimezone()
        except (ZoneInfoNotFoundError, ValueError):
            raise self.web.WebError("time_zone", "指定的时区不可用。") from None

    def format_clock(self, text):
        if self.direct_clock and re.search(
                r"(?:无法|不能|没法|没有(?:权限|能力)|看不到|不知道|不清楚)[^。！？\n]{0,24}(?:时间|几点|时钟|日期|星期几)"
                r"|(?:can't|cannot|unable to|don't have access to)[^.?!\n]{0,45}(?:time|clock|date)", text, re.I):
            try:
                date = self.clock(self.clock_zone)
                label = self.clock_zone or "设备本地时间"
            except self.web.WebError:
                return text
            fields = self.clock_fields(date)
            return f"{label} {date.isoformat(sep=' ', timespec='seconds')}，{fields['weekday']}。"
        if self.clock_used or self.direct_clock:
            try:
                date = self.clock(self.clock_zone)
            except self.web.WebError:
                return text
            fields = self.clock_fields(date)
            for name, value in fields.items():
                text = text.replace("{{"+name+"}}",value)
            if self.direct_clock:
                pattern, replacement = {
                    "time": (r"(?<![\d+\-])(?:[01]?\d|2[0-3])[:：][0-5]\d(?:[:：][0-5]\d)?(?!\d)",
                             lambda m: fields["time_seconds" if len(re.split("[:：]", m[0])) == 3 else "time"]),
                    "date": (r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)", fields["date"]),
                    "weekday": (r"(星期|礼拜|周)[一二三四五六日天]", lambda m: m[1] + fields["weekday"][-1])
                }[self.clock_question]
                if len(re.findall(pattern, text)) == 1:
                    text = re.sub(pattern, replacement, text)
        return text

    @staticmethod
    def clock_fields(date):
        return {"date":date.date().isoformat(),"time":date.strftime("%H:%M"),"time_seconds":date.strftime("%H:%M:%S"),
                "weekday":"星期"+"一二三四五六日"[date.weekday()],"timezone":str(date.tzinfo)}

    async def invoke(self, name, args):
        if name == "send_chat_media":
            ids, reply, addressed = args.get("media"), args.get("reply"), args.get("addressed",True)
            if (set(args) - {"media", "reply", "addressed"} or type(addressed) is not bool
                    or not isinstance(reply, str) or len(reply) > 4000 or not isinstance(ids, list) or len(ids)>2
                    or not all(isinstance(i,str) and i in self.catalog for i in ids)
                    or len(set(ids)) != len(ids) or (addressed and not ids and not reply.strip())):
                raise self.web.WebError("media_selection","模型选择了无效或重复的素材，本轮未发送。")
            if addressed:
                self.attachments = [({"type":"face","id":i[5:]} if i.startswith("face:") else
                                     {"type":"library","id":i}) for i in ids]
            return self.web.ToolEnd(self.format_clock(reply.strip()) if addressed else "")
        if name == "get_current_time":
            zone = args.get("timezone")
            if set(args)-{"timezone"} or (zone is not None and (not isinstance(zone,str) or len(zone)>80)):
                raise self.web.WebError("time_zone", "指定的时区无效。")
            if not self.direct_clock:
                self.clock_zone = self.clock_zone or zone
            date = self.clock(self.clock_zone)
            self.clock_used = True
            fields = self.clock_fields(date)
            return {**fields,"source":"runtime_host_clock","iso8601":date.isoformat(timespec="seconds"),
                    "replyMarkers":{key:"{{"+key+"}}" for key in fields}}
        if self.social:
            return await self.social.invoke(name, args)
        raise self.web.WebError("unknown_tool", "本轮未提供该工具。")
