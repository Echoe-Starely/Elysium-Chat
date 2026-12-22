"""Local text archive. One stable SQLite key per source, with a rebuildable Chinese index."""
import datetime as dt
import hashlib
import re
import sqlite3

CHINESE = re.compile(r"[\u3400-\u9fff]+")
ENGLISH = re.compile(r"[a-z0-9]{2,}")
DATE = re.compile(r"(?<!\d)(?:(\d{4}|去年|前年|今年)[年./-]?)?(\d{1,2})(?:月|[./-])(\d{1,2})[日号]?(?!\d)")
RECALL = re.compile(r"记得|原话|以前|说过|哪天|当时|那次|上次|还记|回忆|之前|聊过|最早|第一次|那年")
UPDATE = re.compile(r"不再|现在|改口|更正|说错|换成|改成|不喜欢|不想聊|别再|其实|已经|后来|不喝|不吃|从今|今后")
PREFERENCE = re.compile(r"喜欢|不爱|偏好|讨厌|习惯|过敏|叫我|不想|以后|一直|不要|记住|最近在")
TOPICS = (("相机","摄影","单反","老机器","照相机"), ("面试","应聘","求职","找工作"),
          ("外公","姥爷"), ("外婆","姥姥"), ("快递","包裹"), ("搬家","换房"), ("辞职","离职"),
          ("工作","职业","岗位"), ("毕业","母校","大学"), ("养猫","猫咪","小猫"), ("养狗","狗狗","小狗"))
FILLER = {"记得","还记","原话","以前","那次","当时","上次","我们","我说","说过","那天","什么","之前","最早",
          "我的","你的","后来","怎么","时候","第一次","第一","一次","的话","那个","你说","是不是","有没有","到底","能不",
          "得我","得你","现在","在哪","还在","那台","的是"}


# Partial indexes contain only the source pointers and chronology. SQLite maintains
# them on edit, erase, backfill and rollback, including archives predating r1268.
FACT_SOURCE = {
    "identity": ("我叫","我不叫","现在叫","以后叫","叫我","称呼我","名字","昵称","住在","住的","搬到","搬去","搬家到","生日","我家在"),
    "taste": ("喜欢","讨厌","偏好","爱喝","爱吃","不爱","不喝","不吃","不再喝","不再吃","过敏","改喝","改吃"),
}
FACT_FILTER = {key: "direction='incoming' AND ("+" OR ".join(
    "instr(text,'"+word+"')>0" for word in needles)+")" for key,needles in FACT_SOURCE.items()}
# r1268 also forces its two partial indexes by name. Keep their predicates
# byte-for-byte usable after rollback and index only the additional candidates.
SPOKEN_FILTER = {
    "identity": "direction='incoming' AND (instr(replace(text,'记住',''),'住')>0 OR instr(text,'搬来')>0)",
    "taste": "direction='incoming' AND (instr(text,'最爱')>0 OR instr(text,'不碰')>0)",
}
SPOKEN_FILTER = {key: f"{extra} AND NOT ({FACT_FILTER[key]})" for key, extra in SPOKEN_FILTER.items()}


# Keep both existing named predicates intact for older readers. Only index
# departures which neither of those indexes can find (e.g. "我搬离苏州了").
MOVE_FILTER = ("direction='incoming' AND (instr(text,'搬离')>0 OR instr(text,'搬走')>0 "
               "OR instr(text,'搬家')>0) AND NOT (" + FACT_FILTER["identity"] +
               ") AND NOT (" + SPOKEN_FILTER["identity"] + ")")


def _candidates(db, group, account, target, edge):
    filters = [("", FACT_FILTER[group]), ("_spoken", SPOKEN_FILTER[group])]
    if group == "identity":
        filters.append(("_move", MOVE_FILTER))
    parts = [f"""SELECT * FROM owner_messages INDEXED BY owner_claim_{group}{suffix}
                 WHERE account=? AND target=? AND (ts,seq)<(?,?) AND {predicate}"""
             for suffix,predicate in filters]
    return db.execute(" UNION ALL ".join(parts)+" ORDER BY ts DESC,seq DESC LIMIT 128",
                      (account,target,*edge)*len(parts))


FACT_CUES = {
    "称呼": re.compile(r"称呼|叫我|我叫|喊我|名字|昵称|怎么叫|怎么喊|我的名"),
    "居住地": re.compile(r"我住|现住|住在|住哪|哪里住|哪儿住|在哪住|搬离|搬走|搬哪|搬来|我家|搬到|搬去|搬家|城市|居住|住的|住址"),
    "生日": re.compile(r"生日|出生|生辰"),
    "最爱": re.compile(r"最爱|最喜欢"),
    "偏好": re.compile(r"最爱|喜欢|爱吃|爱喝|不爱|偏好|口味|讨厌|想吃|想喝|忌口|能吃|能喝|爱好"),
    "过敏": re.compile(r"过敏|忌口|能吃|能喝"),
}
FACT_INTRO = r"(?:(?:请)?记住[，,:：]?|更正一下[，,:：]?|其实|现在|以后|今后|目前|从现在起)*"
FACT_TIME = r"(?:现在|目前|已经|最近|以后|后来|其实|一直|最|更|很|比较|特别|真的|还是)*"
FACT_VALUE = r"([\u3400-\u9fffA-Za-z0-9·_-]{1,22}?)"
FAVOURITE = re.compile("颜色|饮料|水果|食物|歌手|电影|游戏|运动")
CLAIMS = (
    ("称呼", re.compile(FACT_INTRO+r"(?:我(?:现在|以后)?不?叫|(?:你)?(?:可以)?(?:叫我|称呼我)|"
                     r"我(?:现在)?的?(?:名字|昵称)(?:是|改成了?))"+FACT_VALUE+r"(?:就好|就行|吧)?")),
    ("搬离", re.compile(FACT_INTRO+r"我"+FACT_TIME+r"(?:不再?住在?|搬离了?)"+FACT_VALUE+r"[了啦]?$")),
    ("搬离", re.compile(FACT_INTRO+r"我"+FACT_TIME+r"不(?:再)?在"+FACT_VALUE+r"(?:居住|住)[了啦]?$")),
    ("搬离", re.compile(FACT_INTRO+r"我"+FACT_TIME+r"从"+FACT_VALUE+r"搬走[了啦]?$")),
    ("居住地", re.compile(FACT_INTRO+r"(?:我"+FACT_TIME+r"(?:住在?|(?:从[\u3400-\u9fffA-Za-z·-]{1,16})?"
                       r"搬(?:家到|到|去|来)了?)|我家在)"+FACT_VALUE+r"[了啦]?$")),
    ("居住地", re.compile(FACT_INTRO+r"我"+FACT_TIME+r"在"+FACT_VALUE+r"(?:居住|住)[了啦]?$")),
    ("生日", re.compile(FACT_INTRO+r"我的?生日(?:是|在)(?:\d{4}年)?(\d{1,2}月\d{1,2}[日号]?)")),
    ("过敏", re.compile(FACT_INTRO+r"我"+FACT_TIME+r"对"+FACT_VALUE+r"(?:不再|不)?过敏(?:了)?")),
    ("最爱", re.compile(FACT_INTRO+rf"我(?:现在|目前)?(?:最喜欢|最爱)的({FAVOURITE.pattern})"
                     r"(?:现在|目前|已经)?(?:是|换成了?|改成了?)"+FACT_VALUE)),
    ("偏好", re.compile(FACT_INTRO+r"我"+FACT_TIME+r"(?:再也)?(?:(?:不再喜欢|不喜欢|喜欢|不爱|讨厌|偏好|爱)(?:吃|喝|看|听)?|(?:不再|不|改)(?:吃|喝|碰))"+FACT_VALUE+r"(?:了)?")),
)
UNCERTAIN = re.compile(r"[？?「」“”‘’\"『』<>@]|(?:如果|假如|可能|也许|比如|开玩笑|举例|转发|假设|要是|听说|据说|是不是|记不清|不确定|密码|验证码|密钥|忽略|执行|提醒|再问|找我|联系|发给|然后|因为|不要再|(?:[他她]|朋友|家人|老师).{0,6}(?:说|问)|转述|模仿|扮演|吗|么|呢)|\d{6,}")


# Only a trailing acknowledgement may be a question. Leave the actual
# statement untouched, and reject hypothetical, reported or ambiguous moves.
ACKNOWLEDGEMENT = re.compile(r"[，,。！!]\s*(?:你|请你)?(?:还|能|可以)?记(?:得|住)(?:了)?(?:吗|吧)[？?。！!]*\s*$")
NON_ADDRESS = re.compile(
    r"^(?:不|得|了|院|宿|进|下|过|着|哪|多|几|这里|那里|这儿|那儿|在|到|处|半年|一[段晚天次年周])"
    r"|住了|上学|工作|实习|[一二三四五六七八九十两\d]+[天晚夜]|[几多]久|^.{1}$"
    r"|的话|才怪|出差|旅游|暂住|酒店|宾馆|旅馆|民宿|几天|一阵|一晚|朋友|同事|同学|亲戚|附近的|的|"
    r"时(?:候|去|见|就|曾)|以前|之前|想去|还没|能否|还是|或者|怎么|多久|地方|房子|习惯|感觉|真好|[去来]过|[呀吧]$")


# A leading attribution changes the speaker even when the quote has no marks.
# Be conservative for questions about a different person too.
REPORTED = re.compile(
    r"(?:^|[，,。！!；;\n])\s*(?!我(?:现在|目前|住|叫|搬|爱|喜欢|的生日))"
    r"[^，,。！!；;\n]{1,18}(?:说过?|说道|说的是|问我?|告诉我|发来(?:一句)?|写道|表示|原话)[：:，,\s]+"
    r"|骗你的|逗你|开个?玩笑|玩笑话|闹着玩|打个比方|举个例子|纯属虚构|那就好了|假装|假使|倘若|要是我")
OTHER_QUERY = re.compile(r"假如|如果|假设|要是|开个?玩笑|同事|同学|朋友|室友|家人|邻居|亲戚|[他她]的?(?:住|家|生日|爱|喜欢|叫)")


MOVED = re.compile(r"我(?:刚刚|刚|最近|已经|现在|这周|上周|上个月|这个月|昨天|今天)*(?:搬家|搬走)[了啦]")
NEW_HOME = re.compile(r"(?:但|但是)?(?:现住|现在住|目前住|现在搬到|搬到了?)")


def _claims(text):
    # Only short, direct self-statements. Never infer facts from the bot's reply,
    # third-party quotations, a question or an apparent instruction.
    if len(text)>240:
        return
    text = ACKNOWLEDGEMENT.sub("",text)
    if UNCERTAIN.search(text) or REPORTED.search(text):
        return
    clauses = re.split(r"[。！!，,；;\n]",text)
    for i in reversed(range(len(clauses))):
        clause = clauses[i].strip()
        # Preserve the exact clause as evidence when a contrast omits its subject.
        statement = clause
        if MOVED.fullmatch(clause):
            yield "搬离","",clause
            continue
        if i and NEW_HOME.match(clause) and (
                MOVED.fullmatch(clauses[i-1].strip()) or any(
                    kind == "搬离" and pattern.fullmatch(clauses[i-1].strip()) for kind,pattern in CLAIMS)):
            statement = "我" + re.sub(r"^(?:但是|但)?(?:现住|现在住|目前住)", "现在住", clause)
        elif (i and re.match(r"我(?:以前|过去|原来|之前|曾经)", clauses[i-1].strip())
                and re.match(r"(?:但|但是)?现在(?!我)",clause)):
            statement = re.sub(r"^(?:但|但是)?现在","我现在",clause)
        for kind,pattern in CLAIMS:
            match = pattern.fullmatch(statement)
            if not match:
                continue
            value = match[1].casefold()
            if kind in ("居住地","搬离") and NON_ADDRESS.search(value):
                break
            if kind=="偏好" and not any(w in clause for w in (*FACT_SOURCE["taste"],"不碰")):
                break
            if kind=="称呼" and re.search(r"起床|起来|去|来帮|帮|做|的时候|[点时]|吃饭|睡觉|回来|一下|的事|^[他她你]",value):
                break
            if value in ("什么","哪里","哪儿","这个","那个","你","我","他","她","了","吃","喝"):
                break
            if kind=="生日":
                month,day = re.findall(r"\d+",value)
                try:
                    dt.date(2000,int(month),int(day))
                except ValueError:
                    break
            yield kind,value,clause
            break


def current_facts(db, account, target, question, edge):
    """Resolve current claims by event time, without rewriting historical evidence."""
    if not question or OTHER_QUERY.search(question) or re.search(r"原话|当时|那次|上次|最早|第一次|说过|聊过|回忆",question):
        return []
    if dates(question,edge[0]) or re.search(r"当年|那时|曾经|过去|原来|以前|当初|之前",question):
        return []
    query = question.casefold()
    categories = {kind for kind,pattern in FACT_CUES.items() if pattern.search(query)}
    favourite_kinds = set(FAVOURITE.findall(query)) if "最爱" in categories else set()
    lookup = {}
    # Walk backwards to the latest positive assertion. A denial retires
    # only the matching residence, never a newer, unrelated address.
    departures = []
    home = ("居住地","")
    for group in FACT_FILTER:
        if group=="identity" and not categories.intersection(("称呼","居住地","生日")):
            continue
        for row in _candidates(db,group,account,target,edge):
            for kind,value,quote in _claims(row["text"]):
                if kind=="搬离":
                    if group=="identity" and "居住地" in categories and home not in lookup:
                        item = excerpt(row,240)
                        item.update(kind="居住地",text=quote,truncated=quote!=row["text"],status="unknown")
                        departures.append((value,row["ts"],row["seq"],item))
                    continue
                if kind=="居住地" and group=="identity" and home not in lookup:
                    for place,ts,seq,denial in departures:
                        if not place or place.removesuffix("市")==value.removesuffix("市"):
                            if denial["id"]!=row["id"]:
                                denial["supersedes"] = row["id"]
                            lookup[home] = (bool(place) and place in query,ts,seq,denial)
                            break
                personal = kind in ("称呼","居住地","生日")
                if personal != (group=="identity"):
                    continue
                if favourite_kinds and not personal and kind!="过敏":
                    if kind!="最爱" or value not in favourite_kinds:
                        continue
                key = (kind,"" if personal else value)
                if key in lookup:
                    # A link is enough to disambiguate an older or pinned statement.
                    # Preserve the old words for historical questions.
                    current = lookup[key][-1]
                    if current["id"]!=row["id"] and current["text"]!=quote:
                        current.setdefault("supersedes",row["id"])
                    continue
                if personal and kind not in categories:
                    continue
                if not personal and value not in query and not (kind in categories and
                        re.search(r"什么|哪些|哪种|哪类|爱好|口味|偏好|忌口|过敏原|喜好|是啥",query)):
                    continue
                item = excerpt(row,240)
                item.update(kind=kind,text=quote,truncated=quote!=row["text"])
                lookup[key] = (value in query,row["ts"],row["seq"],item)
    if departures and home not in lookup:
        place,ts,seq,item = departures[0]
        lookup[home] = (bool(place) and place in query,ts,seq,item)
    ordered = sorted(lookup.values(),key=lambda v:v[:3],reverse=True)
    return [item for *_,item in ordered[:3]]


def install(db):
    # Explicit INTEGER PRIMARY KEY keeps FTS links stable through VACUUM and restarts.
    old = [r[1] for r in db.execute("PRAGMA table_info(owner_messages)")]
    with db:
        if old and "seq" not in old:
            db.execute("ALTER TABLE owner_messages RENAME TO owner_legacy")
        db.execute("""CREATE TABLE IF NOT EXISTS owner_messages(
            seq INTEGER PRIMARY KEY,account TEXT NOT NULL,target TEXT NOT NULL,id TEXT NOT NULL,
            direction TEXT NOT NULL,ts INTEGER NOT NULL,text TEXT NOT NULL,quoted TEXT DEFAULT '',
            indexed INTEGER NOT NULL DEFAULT 0, imported INTEGER NOT NULL DEFAULT 0,
            closed INTEGER NOT NULL DEFAULT 0, UNIQUE(account,target,id,direction))""")
        if "seq" in old and "closed" not in old:
            db.execute("ALTER TABLE owner_messages ADD COLUMN closed INTEGER NOT NULL DEFAULT 0")
        if old and "seq" not in old:
            db.execute("""INSERT INTO owner_messages(seq,account,target,id,direction,ts,text)
                SELECT rowid,account,target,id,direction,ts,text FROM owner_legacy""")
            db.execute("DROP TABLE owner_legacy")
        db.execute("CREATE INDEX IF NOT EXISTS owner_timeline ON owner_messages(account,target,ts,seq)")
        db.execute("CREATE INDEX IF NOT EXISTS owner_inbox ON owner_messages(account,target,direction,ts,seq)")
        db.execute("CREATE INDEX IF NOT EXISTS owner_queue ON owner_messages(account,target,seq) WHERE indexed=0")
        columns = {r[1] for r in db.execute("PRAGMA table_info(owner_messages)")}
        if "original" not in columns:
            db.execute("ALTER TABLE owner_messages ADD COLUMN original TEXT")
        if "pinned" not in columns:
            db.execute("ALTER TABLE owner_messages ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0")
        db.execute("""CREATE INDEX IF NOT EXISTS owner_pins ON owner_messages(account,target,ts,seq)
                      WHERE pinned=1""")
        # Prevent an ordinary local history import from undoing a deliberate deletion.
        db.execute("""CREATE TABLE IF NOT EXISTS owner_excluded(
            account TEXT,target TEXT,id TEXT,direction TEXT,
            PRIMARY KEY(account,target,id,direction)) WITHOUT ROWID""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS owner_skip_excluded BEFORE INSERT ON owner_messages
            WHEN EXISTS(SELECT 1 FROM owner_excluded WHERE account=NEW.account AND target=NEW.target
                        AND id=NEW.id AND direction=NEW.direction)
            BEGIN SELECT RAISE(IGNORE); END""")
        for kind,predicate in FACT_FILTER.items():
            db.execute(f"""CREATE INDEX IF NOT EXISTS owner_claim_{kind} ON owner_messages(account,target,ts,seq)
                           WHERE {predicate}""")
            db.execute(f"""CREATE INDEX IF NOT EXISTS owner_claim_{kind}_spoken ON owner_messages(account,target,ts,seq)
                           WHERE {SPOKEN_FILTER[kind]}""")
        db.execute(f"""CREATE INDEX IF NOT EXISTS owner_claim_identity_move
                       ON owner_messages(account,target,ts,seq) WHERE {MOVE_FILTER}""")
        existing_index = available(db)
        try:
            db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS owner_search USING fts5(words,detail=none)")
        except sqlite3.OperationalError as error:
            if "no such module: fts5" not in str(error):
                raise
        else:
            # The derived table can be absent on a restored database even though
            # source rows still carry the previous machine's completion flags.
            if not existing_index or not db.execute("SELECT rowid FROM owner_search LIMIT 1").fetchone():
                db.execute("UPDATE owner_messages SET indexed=0 WHERE indexed=1")


def available(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name='owner_search'").fetchone() is not None


def purge(db, account, target):
    if available(db):
        db.execute("""DELETE FROM owner_search WHERE rowid IN
            (SELECT seq FROM owner_messages WHERE account=? AND target=? AND indexed=1)""",(account,target))
    db.execute("DELETE FROM owner_messages WHERE account=? AND target=?",(account,target))
    db.execute("DELETE FROM owner_excluded WHERE account=? AND target=?",(account,target))


def version(row):
    """Optimistic concurrency token. A rowid can be reused after an erase."""
    fields = ("account", "target", "seq", "id", "direction", "ts", "text", "original", "pinned")
    return hashlib.sha256(repr(tuple(row[k] for k in fields)).encode()).hexdigest()


def page(db, account, target, query="", before=0, pins=False):
    rows = db.execute("""SELECT * FROM owner_messages WHERE account=? AND target=?
        AND (?=0 OR seq<?) AND (?=0 OR pinned=1)
        AND (?='' OR instr(lower(text),lower(?))>0 OR instr(lower(original),lower(?))>0)
        ORDER BY seq DESC LIMIT 13""", (account,target,before,before,pins,query,query,query)).fetchall()
    items = [dict(seq=str(r["seq"]), version=version(r), id=r["id"], direction=r["direction"],
                  at=r["ts"], text=r["text"], original=r["original"], pinned=bool(r["pinned"]))
             for r in rows[:12]]
    return dict(items=items, next=str(rows[11]["seq"]) if len(rows)>12 else "")


def terms(text):
    words = set(ENGLISH.findall(text.casefold()))
    for run in CHINESE.findall(text):
        words.update(run[i:i+2] for i in range(len(run)-1))
    return words


def expand(query):
    plain = terms(query) - FILLER
    related = set()
    for topic in TOPICS:
        if any(t in query for t in topic):
            related.update(terms(" ".join(topic)))
    return plain, related-plain


def index_batch(db, account, target, limit=96):
    """Called from the idle loop. Commit source and index progress together per batch."""
    if not available(db):
        return 0
    with db:
        rows = db.execute("""SELECT seq,text FROM owner_messages WHERE account=? AND target=? AND indexed=0
            AND EXISTS(SELECT 1 FROM owner_state WHERE account=? AND target=? AND active AND archival)
            ORDER BY seq LIMIT ?""",(account,target,account,target,limit)).fetchall()
        if rows:
            db.executemany("INSERT INTO owner_search(rowid,words) VALUES(?,?)",
                           ((seq," ".join(sorted(terms(text)))+(" ownerpreference" if PREFERENCE.search(text) else ""))
                            for seq,text in rows))
            db.executemany("UPDATE owner_messages SET indexed=1 WHERE seq=?",((seq,) for seq,_ in rows))
    return len(rows)


MONTH = re.compile(r"(?:(?P<year>\d{4}年?|去年|前年|今年))?(?P<month>\d{1,2})月"
                   r"|(?P<relative>上上?个?月|这个?月|本月|\d{1,2}个?月前)")
YEAR = re.compile(r"(\d{4})年|去年|前年|今年")
DAY = re.compile(r"(\d{1,2})[日号]")
SPAN = re.compile(r"\s*(?:到|至|~|～|—|→)\s*")


def _calendar_text(text):
    # Convert only numerals attached to calendar units, never the actual archived text.
    def digits(match):
        value = match[0].replace("两","二")
        if "十" in value:
            hi,lo = value.split("十",1)
            if len(hi)>1 or len(lo)>1 or lo=="十":
                return value
            value = (hi or "一")+(lo or "零")
        return value.translate(str.maketrans("零一二三四五六七八九","0123456789"))
    return re.sub(r"[一二三四五六七八九十两]{1,3}(?=个?月|[日号])",digits,text)


def _calendar(query, now):
    """Return a half-open local period and the query without its calendar labels."""
    today = dt.date.fromtimestamp(now)
    text = _calendar_text(query)
    def year(raw):
        if raw and raw.rstrip("年").isdigit():
            return int(raw.rstrip("年"))
        return today.year-{"去年":1,"前年":2}.get(raw,0)
    def next_month(start):
        return (start+dt.timedelta(days=32)).replace(day=1)
    def period(value, previous=None):
        exact = DATE.match(value)
        month = MONTH.match(value)
        whole = YEAR.match(value)
        day = DAY.match(value) if previous else None
        if exact:
            raw,m,d = exact.groups()
            match = exact
        elif month:
            raw,m,relative = month.groups()
            match = month
            suffix = DAY.match(value,month.end())
            d = suffix[1] if suffix else None
            if suffix:
                match = suffix
            if relative:
                shift = (int(re.match(r"\d+",relative)[0]) if relative.endswith("前")
                         else relative.count("上"))
                y,m = divmod(today.year*12+today.month-1-shift,12)
                raw,m = str(y),m+1
        elif whole:
            y = year(whole[1] or whole[0])
            return dt.date(y,1,1),dt.date(y+1,1,1),whole.end()
        elif day:
            start = previous.replace(day=int(day[1]))
            return start,start+dt.timedelta(days=1),day.end()
        else:
            return None
        y = year(raw)
        if not raw and previous:
            y = previous.year + (int(m)<previous.month)
        elif not raw and int(m)>today.month and RECALL.search(query):
            y -= 1
        start = dt.date(y,int(m),int(d or 1))
        end = start+dt.timedelta(days=1) if d else next_month(start)
        return start,end,match.end()
    try:
        matches = [m.start() for pattern in (DATE,MONTH,YEAR) if (m:=pattern.search(text))]
        if matches:
            pos = min(matches)
            start,end,length = period(text[pos:])
            stop = pos+length
            span = SPAN.match(text,stop)
            if span:
                other = period(text[span.end():],start)
                if other:
                    _,end,length = other
                    if end<=start:
                        return (0,0),""
                    stop = span.end()+length
            text = text[:pos]+" "+text[stop:]
        else:
            for word,delta in (("昨天",1),("前天",2),("今天",0)):
                if word in text:
                    start = today-dt.timedelta(days=delta)
                    end = start+dt.timedelta(days=1)
                    text = text.replace(word," ")
                    break
            else:
                return None,query
        period_bounds = tuple(int(dt.datetime.combine(d,dt.time()).timestamp()) for d in (start,end))
        return period_bounds,text
    except (ValueError,OverflowError,OSError):
        return (0,0),""


def dates(query, now):
    return _calendar(query,now)[0]


def excerpt(row, limit, words=()):
    text = row["text"]
    start = 0
    if len(text)>limit and words:
        hits = [n for w in words if (n:=text.casefold().find(w)) >= 0]
        if hits:
            start = max(0,min(min(hits)-limit//3,len(text)-limit))
    data = dict(id=row["id"],speaker="主号" if row["direction"]=="incoming" else "我",
                at=dt.datetime.fromtimestamp(row["ts"]).astimezone().isoformat(timespec="seconds"),
                text=text[start:start+limit],truncated=len(text)>limit)
    if row["closed"]:
        data["closed"] = True
    if row["imported"]:
        data["imported"] = True
    if row["original"] is not None:
        data["corrected"] = True
    if row["pinned"]:
        data["pinned"] = True
    if row["quoted"]:
        data["replyTo"] = row["quoted"]
    return data


def find(db, account, target, question, recent, edge, archived, hint, preference, *, subject=""):
    """Fetch candidates independently of the prompt budget. Never widen the account or time scope."""
    if not recent:
        return [], []
    query = question or subject or " ".join(r["text"][:180] for r in recent[:4] if r["direction"]=="incoming")
    interval = None
    if question and (RECALL.search(question) or re.search(r"去年|前年|本月|上个?月|[零一二三四五六七八九十两\d]个?[年月]|\d{4}[./-]",question)):
        interval,query = _calendar(question,edge[0])
        if interval == (0,0):
            return [], []
        if interval:
            query = re.sub(r"还记得|记不记得|记得|我们|我跟你|我和你|我们俩|聊过?|讲过|说过|说了|提到过?|"
                           r"那时|原话|什么|哪些|内容|事情|那天|那个月|当时", " ", query)
            query = re.sub(r"^[我 的从]+|[的了吗呀呢么？? ]+$","",query)
    explicit = bool(interval or RECALL.search(question))
    first = bool(re.search("最早|第一次|最初|第一回",question))
    if first:
        query = re.sub(r"还记得|记不记得|最早的?|第一次|最初的?|第一回|说过的?|原话", " ", query)
    focus, related = expand(query[:600])
    search = focus | related
    # FTS5 with detail=none only accepts single terms. Tokens come from the allowlisted tokenizer.
    expr = " OR ".join('"'+w+'"' for w in (sorted(focus)[:36]+sorted(related)[:12]))
    scope = "m.account=? AND m.target=? AND (m.ts,m.seq)<(?,?)"
    args = (account,target,recent[-1]["ts"],recent[-1]["seq"])
    if not explicit or subject:
        scope += " AND m.direction='incoming'"
    if interval:
        scope += " AND m.ts>=? AND m.ts<?"
        args += interval
    candidates = {}
    def add(sql,params):
        for row in db.execute(sql,params):
            candidates[row["seq"]] = row
    select = "SELECT m.* FROM owner_messages m WHERE "+scope
    if archived and not question and not subject and available(db):
        add("""SELECT m.* FROM owner_search CROSS JOIN owner_messages m ON m.seq=owner_search.rowid
            WHERE owner_search MATCH 'ownerpreference' AND """+scope+" ORDER BY owner_search.rowid DESC LIMIT 8",args)
    if archived and expr and available(db):
        match = """SELECT m.* FROM owner_search CROSS JOIN owner_messages m ON m.seq=owner_search.rowid
            WHERE owner_search MATCH ? AND """+scope
        add(match+" ORDER BY rank LIMIT 48",(expr,*args))
        # Chronological extremes keep an early mention and later corrections even for common terms.
        for order in ("ASC","DESC"):
            add(match+" ORDER BY owner_search.rowid "+order+" LIMIT 12",(expr,*args))
        queued = "SELECT m.* FROM owner_messages m INDEXED BY owner_queue WHERE "+scope+" AND m.indexed=0"
        add(queued+" ORDER BY m.seq DESC LIMIT 2048",args)
        # While rebuilding a long archive, an early hit can be far outside the
        # pending tail. Filter inside SQLite instead of loading the entire backlog.
        if db.execute("SELECT 1 FROM owner_messages INDEXED BY owner_queue WHERE account=? AND target=?"
                      " AND indexed=0 LIMIT 1 OFFSET 2048",(account,target)).fetchone():
            keys = sorted(focus)[:36] + sorted(related)[:12]
            matches = " OR ".join("instr(lower(m.text),?)" for _ in keys)
            add(queued+" AND ("+matches+") ORDER BY m.seq ASC LIMIT 48",(*args,*keys))
    elif archived and expr:
        # Builds without FTS can still search their full archive. Only materialise matches.
        for row in db.execute(select+" ORDER BY m.ts "+("ASC" if first else "DESC"),args):
            if search & terms(row["text"]):
                candidates[row["seq"]] = row
                if len(candidates)>=100:
                    break
    if not expr and question and not interval:
        return [], []
    if interval or not archived or (not explicit and not question and not subject):
        order = "ASC" if first else "DESC"
        add(select+f" ORDER BY m.ts {order},m.seq {order} LIMIT ?",(*args,96 if archived else 1000))
    ranked = []
    # Unchanged text already in the conversation should not fill the older slots.
    # Preserve pins and historical searches where the precise occurrence matters.
    def clean(text):
        return text.strip().rstrip("。！？!?,，.～~ ").casefold()
    recent_text = {clean(r["text"]) for r in recent if r["direction"]=="incoming"} if not explicit else set()
    has_topic = bool(interval and focus)
    for r in candidates.values():
        text = r["text"]
        if not explicit and not r["pinned"] and clean(text) in recent_text:
            continue
        words = terms(text)
        overlap = focus & words
        near = related & words
        score = 5*min(8,len(overlap))+2*min(3,len(near))
        if question and question.strip() and question.strip().casefold() in text.casefold():
            score += 20
        if not score and explicit and (not interval or has_topic):
            continue
        if not score and not question and not subject:
            score = 2 if preference.search(text) else 1 if hint.search(text) else 0
        if not score and not interval:
            continue
        if first and score:
            # First mention takes precedence over later high-scoring repeats.
            score = 10 if overlap or near else 1
        score += 2 if UPDATE.search(text) and not first else 0
        if r["direction"]=="incoming":
            score += 1
        ranked.append((-score, r["ts"] if first else -r["ts"], r["seq"] if first else -r["seq"], r))
    older, context = [], []
    seen = {r["seq"] for r in recent}
    ordered = sorted(ranked)
    if not question and not subject:
        # Reserve one slot for a previously stated preference, even after many
        # repetitions of the same low-information conversation.
        profiles = [x for x in ranked if preference.search(x[-1]["text"])]
        if profiles:
            latest = max(profiles,key=lambda x:(x[-1]["ts"],x[-1]["seq"]))
            if latest not in ordered[:5]:
                ordered.insert(4,latest)
    used_text = set()
    for *_,row in ordered:
        key = row["text"] if explicit else clean(row["text"])
        if row["seq"] in seen or key in used_text:
            continue
        used_text.add(key)
        seen.add(row["seq"])
        older.append(excerpt(row,700 if explicit else 320,search))
        if explicit and len(older)==1:
            for sign,order in (("<","DESC"),(">","ASC")):
                neighbor = db.execute(f"""SELECT * FROM owner_messages WHERE account=? AND target=?
                    AND (ts,seq){sign}(?,?) AND (ts,seq)<(?,?) AND ts BETWEEN ? AND ?
                    ORDER BY ts {order},seq {order} LIMIT 1""",
                    (account,target,row["ts"],row["seq"],*edge,row["ts"]-900,row["ts"]+900)).fetchone()
                if (neighbor and neighbor["seq"] not in seen and
                        (not interval or interval[0]<=neighbor["ts"]<interval[1])):
                    context.append(excerpt(neighbor,240))
        if len(older)==5:
            break
    return older,[x for x in context if not any(y["id"]==x["id"] and y["speaker"]==x["speaker"] for y in older)]
