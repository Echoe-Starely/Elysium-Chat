"""A provider rejection may shrink the in-flight prompt, never the stored conversation."""
import json
import re


LIMIT_CODES = {"context_length_exceeded", "context_window_exceeded", "max_context_length_exceeded",
               "prompt_too_long", "input_too_long", "input_token_limit_exceeded"}
LIMIT_DESCRIPTION = re.compile(
    r"(?:maximum context length|context window).{0,80}(?:exceed|requested|resulted in|too (?:large|long))"
    r"|(?:exceed\w*|longer than).{0,60}(?:context (?:window|length)|maximum input tokens)"
    r"|(?:prompt|input) is too long.{0,80}tokens"
    r"|(?:上下文|输入).{0,15}(?:超出|超过).{0,15}(?:限制|上限|最大长度|窗口)", re.I)


def exceeded(error):
    """Do not infer overflow from an HTTP status, output truncation or token quota."""
    if not isinstance(error, dict):
        return False
    codes = {v.lower() for v in (error.get("type"), error.get("code")) if isinstance(v, str)}
    if codes & LIMIT_CODES:
        return True
    detail = error.get("message")
    return (not codes - {"invalid_request_error", "bad_request", "invalid_request", "invalid_parameter_error"}
            and isinstance(detail, str) and bool(LIMIT_DESCRIPTION.search(detail[:600])))


def owner_history(history):
    # Keep the actual evidence for due or rescheduled plans even if it was in recent.
    protected = {p["id"] for p in history.get("appointments", [])}
    protected.update(p["changedBy"] for p in history.get("rescheduling", []))
    def needed(row):
        # A pin already present in recent/older is not duplicated in history["pinned"].
        return row.get("pinned") or (row["speaker"] == "主号" and row["id"] in protected)
    recent = history["recent"]
    keep = min(4, max(1, len(recent)//2))
    result = dict(history,
                  recent=[r for i, r in enumerate(recent) if i >= len(recent)-keep or needed(r)],
                  older=[r for i, r in enumerate(history["older"]) if i < 2 or needed(r)])
    result.pop("aroundMatch", None)
    return result


def _json_message(message, value):
    return dict(message, content=json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def _tool_excerpt(message, name):
    """Shorten only known read results. Retain tool ids, source ids and pagination."""
    if name not in ("web_fetch", "web_search", "recall_account_memory"):
        return message
    try:
        result = json.loads(message["content"])
    except (TypeError, ValueError, RecursionError):
        return message
    if not isinstance(result, dict):
        return message
    if name == "web_fetch":
        rows, key, limit = [result], "content", 1600
    elif name == "web_search":
        rows, key, limit = result.get("results"), "summary", 320
    else:
        rows, key, limit = result.get("items"), "text", 400
    changed = False
    for row in rows if isinstance(rows, list) else ():
        if isinstance(row, dict) and isinstance(row.get(key), str) and len(row[key]) > limit:
            row[key] = row[key][:limit]
            row["truncated"] = True
            changed = True
    return _json_message(message, result) if changed else message


def qq_request(request, model):
    """The final user message and subsequent tool protocol form one indivisible turn."""
    messages = request["messages"]
    last = next((i for i in reversed(range(len(messages))) if messages[i]["role"] == "user"), None)
    if last is None:
        return None
    if "_reviewMaterial" in model:
        # Only the worker can designate an unattended review, never JSON sent by a QQ contact.
        review = model["_reviewMaterial"]
        history = owner_history(review["history"])
        if history == review["history"]:
            return None
        material = dict(review, history=history)
        packed = messages[:last] + [_json_message(messages[last], material)] + messages[last+1:]
    else:
        packed = []
        keep = min(2, sum(m["role"] != "system" for m in messages[:last]) // 2)
        for i, message in enumerate(messages[:last]):
            if (message["role"] == "system" or message is model.get("_siteEvidence")
                    or message is model.get("_siteCaption")):
                packed.append(message)
            elif message is model.get("_referenceMessage"):
                continue
            elif message is model.get("_ownerMessage"):
                history = model["_ownerHistory"]
                compact = owner_history(history)
                packed.append(_json_message(message, compact) if compact != history else message)
            elif message is model.get("_topicMessage"):
                topic = json.loads(message["content"])
                rows = topic.get("messages", [])
                packed.append(_json_message(message, dict(topic, messages=rows[-3:])) if len(rows) > 3 else message)
            elif message["role"] == "tool" or message.get("tool_calls"):
                packed.append(message)
            elif i >= last - keep and len(message["content"]) <= 600:
                packed.append(message)
        names = {}
        for message in messages[last:]:
            for call in message.get("tool_calls") or ():
                names[call["id"]] = call["function"]["name"]
            if message["role"] == "tool":
                message = _tool_excerpt(message, names.get(message["tool_call_id"]))
            packed.append(message)
    if packed == messages:
        return None
    return dict(request, messages=packed)
