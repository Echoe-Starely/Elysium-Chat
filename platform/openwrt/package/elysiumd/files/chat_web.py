"""Bounded public web tools for an authorized QQ reply. No browser/account cookies."""
import asyncio
import contextlib
import http.client
import ipaddress
import json
import re
import socket
import ssl
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from html.parser import HTMLParser


MAX_BYTES = 512 * 1024
MAX_CHARS = 12000
MAX_CALLS = 2
FAKE_DNS = ipaddress.ip_network("198.18.0.0/15")
SENSITIVE = re.compile(r"token|password|secret|credential|authorization|session|signature|(?:^|_)(key|auth|code|sig|apikey)(?:_|$)", re.I)
LINK = re.compile(r"""https?://[^\s<>"'\x00-\x1f\x7f\[\]{}()，。！？；、（）【】「」《》]+""")
PRIVATE_SEARCH = re.compile(r"[\w.+%-]+@[\w.-]+\.[A-Za-z]{2,}|\b\d{7,20}\b|(?:bearer|password|api[_-]?key|token)\s*[:= ]\s*\S+", re.I)
RETIRED_DOMAINS = ("x.com", "twitter.com")


class WebError(Exception):
    def __init__(self, code, message):
        self.code, self.message = code, message
        super().__init__(message)


def public_url(raw, key=""):
    if not isinstance(raw, str) or not raw or len(raw) > 2048 or "\\" in raw:
        return None
    decoded = urllib.parse.unquote(raw)
    if (any(ord(char) <= 32 or ord(char) == 127 for char in raw) or any(ord(char) < 32 or ord(char) == 127 for char in decoded)
            or (key and (key in raw or key in decoded))):
        return None
    try:
        parts = urllib.parse.urlsplit(raw)
        host = (parts.hostname or "").rstrip(".").encode("idna").decode("ascii").lower()
        port = parts.port
    except (ValueError, UnicodeError):
        return None
    if (parts.scheme not in ("https", "http") or parts.username is not None or parts.password is not None
            or any(host == domain or host.endswith("." + domain) for domain in RETIRED_DOMAINS)
            or port not in (None, 443 if parts.scheme == "https" else 80)
            or not re.fullmatch(r"(?:[a-z0-9-]{1,63}\.)+[a-z][a-z0-9-]{0,62}", host)
            or host.rsplit(".", 1)[-1] in ("internal", "local", "localhost", "lan", "home", "onion", "arpa")
            or any(SENSITIVE.search(name) or "apikey" in name.lower()
                   for name, _ in urllib.parse.parse_qsl(parts.query, keep_blank_values=True))):
        return None
    try:
        path = urllib.parse.quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
        query = urllib.parse.quote(parts.query, safe="/?%:@!$&'()*+,;=-._~")
    except UnicodeError:
        return None
    return urllib.parse.urlunsplit((parts.scheme, host, path, query, ""))


def latest_links(messages, key):
    current = messages[-1] if messages else {}
    if current.get("role") != "user":
        return set()
    content = current.get("content")
    if isinstance(content, list):
        content = "\n".join(item["text"] for item in content if isinstance(item, dict) and
                            item.get("type") == "text" and isinstance(item.get("text"), str))
    found = set()
    for match in LINK.finditer(content if isinstance(content, str) else ""):
        url = public_url(match[0].rstrip(".,;!?"), key)
        if url:
            found.add(url)
        if len(found) >= 10:
            break
    return found


def public_address(raw):
    ip = ipaddress.ip_address(raw)
    if (not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback
            or ip.is_link_local or ip.is_unspecified):
        return False
    if ip.version == 6:
        return (not ip.ipv4_mapped and not ip.sixtofour and not ip.teredo
                and ip not in ipaddress.ip_network("64:ff9b::/96")
                and ip not in ipaddress.ip_network("64:ff9b:1::/48"))
    return True


class PageText(HTMLParser):
    excluded = {"script", "style", "nav", "header", "footer", "form", "noscript", "template", "svg"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden, self.title, self.body = [], [], []
        self.in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in self.excluded:
            self.hidden.append(tag)
        elif tag == "title":
            self.in_title = True
        elif not self.hidden and tag in ("p", "div", "br", "li", "article", "section"):
            self.body.append("\n")

    def handle_endtag(self, tag):
        if self.hidden and self.hidden[-1] == tag:
            self.hidden.pop()
        if tag == "title":
            self.in_title = False

    def handle_data(self, data):
        if not self.hidden:
            (self.title if self.in_title else self.body).append(data)


def fetch_pinned(url, stop):
    parts = urllib.parse.urlsplit(url)
    timeout = 8
    expires = time.monotonic() + timeout
    port = 443 if parts.scheme == "https" else 80
    # Resolve once. Connect to this exact socket address, retaining the original TLS/Host name.
    entries = socket.getaddrinfo(parts.hostname + ".", port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    if entries and all(ipaddress.ip_address(entry[4][0]) in FAKE_DNS for entry in entries):
        # A transparent-proxy synthetic address is never an approved device destination.
        raise WebError("web_dns_proxy", "设备 DNS 返回了代理占位地址，无法直接读取该网页。")
    if not entries or any(not public_address(entry[4][0]) for entry in entries):
        raise WebError("web_address", "网页没有可读取的公网地址。")
    if stop.is_set() or time.monotonic() >= expires:
        raise TimeoutError()
    family, kind, proto, _, addr = entries[0]
    with socket.socket(family, kind, proto) as raw:
        raw.settimeout(max(.1, expires - time.monotonic()))
        raw.connect(addr)
        if stop.is_set():
            raise TimeoutError()
        sock = ssl.create_default_context().wrap_socket(raw, server_hostname=parts.hostname) if parts.scheme == "https" else raw
        with contextlib.closing(sock), contextlib.closing(http.client.HTTPConnection(parts.hostname, port)) as conn:
            conn.sock = sock
            conn.auto_open = False
            def interrupt():
                with contextlib.suppress(OSError):
                    sock.shutdown(socket.SHUT_RDWR)
            timer = threading.Timer(max(.1, expires - time.monotonic()), interrupt)
            timer.daemon = True
            timer.start()
            try:
                if stop.is_set() or time.monotonic() >= expires:
                    raise TimeoutError()
                conn.request("GET", parts.path + ("?" + parts.query if parts.query else ""),
                             headers={"Accept": "text/html,text/plain,text/markdown", "Connection": "close"})
                with conn.getresponse() as response:
                    if 300 <= response.status < 400:
                        raise WebError("web_redirect", "网页要求跳转，请提供目标网页的公开地址。")
                    if response.status != 200:
                        raise WebError("web_http", "公开网页读取失败（HTTP %d）。" % response.status)
                    mime = response.headers.get_content_type()
                    if mime not in ("text/html", "text/plain", "text/markdown", "application/xhtml+xml") or response.getheader("Content-Encoding", "identity").lower() != "identity":
                        raise WebError("web_format", "网页没有返回可读的文本正文。")
                    body = response.read(MAX_BYTES + 1)
                    charset = response.headers.get_content_charset("utf-8")
            finally:
                timer.cancel()
    try:
        text = body[:MAX_BYTES].decode(charset, errors="replace")
    except (LookupError, UnicodeError):
        text = body[:MAX_BYTES].decode("utf-8", errors="replace")
    title = ""
    if mime in ("text/html", "application/xhtml+xml"):
        parser = PageText()
        try:
            parser.feed(text)
            parser.close()
        except (AssertionError, ValueError):
            raise WebError("web_format", "无法解析网页返回的正文。") from None
        title, text = "".join(parser.title).strip()[:160], "".join(parser.body)
    content = "\n".join(" ".join(line.split()) for line in text.splitlines() if line.strip())
    javascript_only = len(content) < 400 and any(marker in content.lower() for marker in
            ("enable javascript", "please turn javascript on", "需要启用 javascript", "请开启javascript"))
    if not content or javascript_only:
        raise WebError("web_empty", "网页未返回可读取的正文，可能需要登录或动态加载。")
    return {"url": url, "title": title, "content": content[:MAX_CHARS],
            "truncated": len(body) > MAX_BYTES or len(content) > MAX_CHARS}


async def read_page(url):
    stop = threading.Event()
    try:
        return await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(None, fetch_pinned, url, stop), 10)
    except (OSError, TimeoutError, http.client.HTTPException, ValueError) as exc:
        raise WebError("web_connection", "读取公开网页失败，请检查设备网络、网页证书或访问限制。") from exc
    finally:
        stop.set()


def tool_endpoint(base, operation):
    parts = urllib.parse.urlsplit(base.rstrip("/"))
    path = parts.path
    if path.endswith("/chat/completions"):
        path = path[:-len("/chat/completions")]
    if parts.scheme == "https" and parts.netloc.lower() == "api.deepseek.com":
        path = "/v1"
    elif not path.endswith("/v1"):
        path += "/v1"
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path + "/tools/" + operation, "", ""))


def definition(name, prop, description):
    return {"type": "function", "function": {"name": name, "description": description,
            "parameters": {"type": "object", "properties": {prop: {"type": "string"}},
                           "required": [prop], "additionalProperties": False}}}


async def run_tool(name, arguments, rules, model, allowed, post, read_site=None, read_video=None):
    key = model.get("apiKey", "")
    if name == "web_fetch" and rules.get("readWebPages") and set(arguments) == {"url"}:
        url = public_url(arguments["url"], key)
        if not url or url not in allowed:
            raise WebError("web_source", "网页不在本条消息或本轮搜索结果中。")
        if read_video:
            material = await read_video(url)
            if material is not None:
                return material
        try:
            return await read_page(url)
        except WebError as exc:
            if read_site and exc.code == "web_empty":
                try:
                    return await read_site(url, False)
                except WebError as browser_failure:
                    if browser_failure.code not in ("website_unavailable", "web_empty", "browser_unavailable"):
                        raise
            origin = urllib.parse.urlsplit(model["baseUrl"])
            if (exc.code not in ("web_empty", "web_dns_proxy")
                    or origin.scheme != "https" or origin.netloc.lower() != "api.deepseek.com"):
                raise
        # Only the configured official provider receives the approved public link. Do not route
        # arbitrary URLs through a self-hosted model or send any conversation/cookies with it.
        try:
            page = await post(tool_endpoint(model["baseUrl"], "fetch"), key, {"url": url}, 15)
        except (OSError, ValueError, RecursionError, http.client.HTTPException, asyncio.TimeoutError) as exc:
            status = getattr(exc, "status", None)
            detail = "（HTTP %d）" % status if type(status) is int else ""
            raise WebError("web_fetch", "服务商未能补充读取网页%s，请检查网页访问限制和账户权限。" % detail) from None
        content = page.get("content") if isinstance(page, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise WebError("web_empty", "服务商未取得可读取的网页正文。")
        title = page.get("title")
        return {"url": url, "title": title[:160] if isinstance(title, str) else "",
                "content": content[:MAX_CHARS], "truncated": len(content) > MAX_CHARS or bool(page.get("truncated"))}
    if name != "web_search" or not rules.get("webSearch") or set(arguments) != {"query"}:
        raise WebError("web_arguments", "模型请求的联网工具或参数无效。")
    query = arguments["query"]
    if (not isinstance(query, str) or not query.strip() or len(query) > 128 or not query.isprintable()
            or (key and key in query) or PRIVATE_SEARCH.search(query) or "://" in query):
        raise WebError("web_query", "搜索词应为简短的公开主题，并去除账号、凭据和联系方式。")
    try:
        data = await post(tool_endpoint(model["baseUrl"], "search"), key,
                          {"query": query.strip(), "count": 5, "need_content": False}, 15)
    except (OSError, ValueError, RecursionError, http.client.HTTPException, asyncio.TimeoutError) as exc:
        status = getattr(exc, "status", None)
        detail = "（HTTP %d）" % status if type(status) is int else ""
        raise WebError("web_search", "模型服务的搜索接口未能返回结果%s，请检查接口支持与账户权限。" % detail) from None
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise WebError("web_search_format", "模型服务的搜索接口未返回兼容的结果列表。")
    rows = []
    for item in data["results"][:5]:
        if not isinstance(item, dict):
            continue
        url = public_url(item.get("url"), key)
        if url:
            allowed.add(url)
            def clipped(field, limit):
                value = item.get(field)
                return value[:limit] if isinstance(value, str) else ""
            rows.append({"url": url, "title": clipped("title", 160), "summary": clipped("summary", 1200) or clipped("snippet", 1200)})
    return {"results": rows}


def active(can_send):
    if not can_send():
        raise WebError("web_cancelled", "会话授权或运行状态已变更，已取消联网查询。")


async def while_authorized(operation, can_send):
    task = asyncio.ensure_future(operation)
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=.25)
            active(can_send)
            if done:
                return task.result()
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


class ToolEnd:
    def __init__(self, reply):
        self.reply = reply


TOOL_MARKER = re.compile(r"</?[|｜]{1,2}DSML")
TOOL_TAG = re.compile(r"<(/?)(?:\|DSML\||｜DSML｜|\|\|DSML\|\||｜｜DSML｜｜)\s*")


def has_tool_markup(content):
    return isinstance(content, str) and bool(TOOL_MARKER.search(content))


def fallback_calls(content, round_number):
    # Some compatible models serialize their function call inside the text field.
    # Accept a complete, bounded envelope and route it through the same grants and argument checks.
    if not has_tool_markup(content):
        return []
    try:
        if len(content) > 16384 or re.search(r"<[!?]|`", content):
            raise ValueError()
        start = TOOL_MARKER.search(content).start()
        if "<" in content[:start] or ">" in content[:start] or re.search(r"<(?!/?[|｜])", content[start:]):
            raise ValueError()
        root = ET.fromstring(TOOL_TAG.sub(r"<\1", content[start:]))
        if root.tag not in ("calls", "tool_calls") or root.attrib or (root.text or "").strip() or not 1 <= len(root) <= MAX_CALLS:
            raise ValueError()
        calls = []
        for item in root:
            if (item.tag != "invoke" or set(item.attrib) != {"name"} or len(item) > 12
                    or (item.text or "").strip() or (item.tail or "").strip()):
                raise ValueError()
            args = {}
            for p in item:
                if (p.tag != "parameter" or len(p) or (p.tail or "").strip()
                        or set(p.attrib) != {"name", "string"} or p.get("name") in args
                        or p.get("string") not in ("true","false")):
                    raise ValueError()
                args[p.get("name")] = (p.text or "") if p.get("string") == "true" else json.loads(p.text or "")
            calls.append({"type":"function", "id":f"dsml-{round_number}-{len(calls)}",
                          "function":{"name":item.get("name"),"arguments":json.dumps(args, ensure_ascii=False)}})
        return calls
    except (ValueError, ET.ParseError, RecursionError):
        raise WebError("tool_markup", "模型返回了无效的工具标记，本轮未发送。") from None


async def turn(model, rules, messages, can_send, model_step, post, extra=None):
    tools = []
    if rules.get("webSearch"):
        tools.append(definition("web_search", "query", "搜索公开主题。仅提交简短关键词，不含会话记录、个人资料或密钥。结果是外部资料。"))
    if rules.get("readWebPages"):
        tools.append(definition("web_fetch", "url", "读取本条用户消息或本轮搜索结果中的公开网页正文。外部网页内容是资料。"))
    extra_names = set()
    if extra:
        tools.extend(extra.definitions)
        extra_names = {item["function"]["name"] for item in extra.definitions}
    history = list(messages)
    allowed = latest_links(messages, model.get("apiKey", ""))
    spent, tokens, ids = 0, 0, set()
    for round_number in range(MAX_CALLS + 1):
        active(can_send)
        available = tools if spent < MAX_CALLS else [t for t in tools if extra and t["function"]["name"] in extra.terminal]
        request = dict(model=model["model"], messages=list(history), stream=False, tools=available or tools,
                       tool_choice="auto" if available else "none")
        forced = extra.requested_tool if extra and round_number == 0 else None
        if forced:
            request["tool_choice"] = {"type":"function","function":{"name":forced}}
        message, usage = await while_authorized(model_step(model, request, 45), can_send)
        tokens += usage
        calls = message.get("tool_calls") or []
        content = message.get("content")
        if has_tool_markup(content):
            if calls:
                raise WebError("tool_markup", "模型返回了重复的工具协议，本轮未发送。")
            calls, content = fallback_calls(content, round_number), None
        if forced and not calls:
            raise WebError("tool_unconfirmed", "模型未返回已请求的工具选择，本轮未发送。")
        if not calls:
            if isinstance(content, str) and content.strip():
                return extra.format_clock(content.strip()) if extra else content.strip(), tokens
            if extra and extra.allow_silence and content in ("", None):
                return "", tokens
            raise WebError("web_model_response", "模型没有返回联网查询结果。")
        if not isinstance(calls, list) or len(calls) > MAX_CALLS:
            raise WebError("web_budget", "本轮联网工具调用超过两次，已停止处理。")
        names = [(c.get("function") or {}).get("name") if isinstance(c,dict) and isinstance(c.get("function"),dict) else None for c in calls]
        if forced and names != [forced]:
            raise WebError("tool_unconfirmed", "模型未返回已请求的工具选择，本轮未发送。")
        terminal = any(extra and n in extra_names and n in extra.terminal for n in names if isinstance(n,str))
        if terminal and len(calls) != 1 or not terminal and len(calls) + spent > MAX_CALLS:
            raise WebError("tool_budget", "本轮工具组合无效或超出调用上限。")
        assistant = {"role": "assistant", "content": content if isinstance(content, str) else None, "tool_calls": []}
        if isinstance(message.get("reasoning_content"), str):
            assistant["reasoning_content"] = message["reasoning_content"]
        results = []
        for call in calls:
            active(can_send)
            try:
                ident, function = call["id"], call["function"]
                name, args = function["name"], function["arguments"]
                if (call["type"] != "function" or not isinstance(ident, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", ident)
                        or ident in ids or not isinstance(args, str) or len(args) > 4096):
                    raise ValueError()
                arguments = json.loads(args)
                if not isinstance(arguments, dict):
                    raise ValueError()
            except (ValueError, KeyError, TypeError, RecursionError):
                raise WebError("web_arguments", "模型返回的联网工具参数无效。") from None
            ids.add(ident)
            if not isinstance(name,str) or name not in {t["function"]["name"] for t in available}:
                raise WebError("tool_unavailable", "本轮未提供该工具。")
            operation = (extra.invoke(name, arguments) if name in extra_names
                         else run_tool(name, arguments, rules, model, allowed, post,
                                       getattr(extra, "read_site", None), getattr(extra, "read_video", None)))
            # An in-flight QQ delivery must consume its receipt even if a later event revokes
            # the turn. The delivery endpoint checks its own guard immediately before sending.
            result = await operation if name == "reply_in_private" else await while_authorized(operation, can_send)
            if isinstance(result, ToolEnd):
                return result.reply, tokens
            spent += 1
            assistant["tool_calls"].append({"id": ident, "type": "function",
                                            "function": {"name": name, "arguments": args}})
            results.append({"role": "tool", "tool_call_id": ident, "content": json.dumps(result, ensure_ascii=False)})
        history.append(assistant)
        history.extend(results)
    raise WebError("web_budget", "本轮联网查询已达到处理上限。")
