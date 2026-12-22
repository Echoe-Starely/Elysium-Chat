"""Bounded text and image Chat Completions for private Bilibili reading."""
import asyncio
import base64
import errno
import http.client
import json
import re
import socket
import sys
import threading
import time
from urllib.parse import urlsplit

from chat_context import exceeded


class FishError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


class ReplyError(FishError):
    """Only fixed local reason codes may reach the service log."""
    def __init__(self, reason, retryable=True):
        super().__init__("model_response")
        self.reason, self.retryable = reason, retryable


class ProviderFailure(FishError):
    """Transport metadata retained locally; never store provider text or response bodies."""
    def __init__(self, code, phase, status=None, *, transient=False):
        super().__init__(code)
        self.phase, self.status, self.transient = phase, status, transient


class ContextLimit(ProviderFailure):
    """An explicit rejection before generation. Keep the stable public error contract."""
    def __init__(self, status):
        super().__init__("model_unavailable", "http", status)


class RecallModelCalls:
    """One retry allowance shared by the candidates and vision/writing stages of one accepted round."""
    def __init__(self, confirm):
        self.confirm = confirm
        self.retry_available = True
        self.frame_evidence = []
        self.stage = None

    async def call(self, stage, request, *args):
        self.stage = stage
        deadline = time.monotonic() + MODEL_TIMEOUT
        for attempt in (1, 2):
            try:
                if attempt == 1:
                    return await request(*args)
                await asyncio.sleep(1)
                await self.confirm()
                # A retry uses only the original call's remaining time and at most 45 additional seconds.
                remaining = min(45, deadline - time.monotonic())
                if remaining <= 0:
                    raise FishError("model_timeout")
                if request in (complete, complete_json):
                    return await request(*args, timeout=remaining)
                return await asyncio.wait_for(request(*args), timeout=remaining)
            except ProviderFailure as error:
                error.recall_stage = stage
                error.recall_attempt = attempt
                diagnostic = f"http-{error.status}" if error.status is not None else error.phase
                print(f"Bilibili recall model: {stage} attempt {attempt} {diagnostic} {error.code}",
                      file=sys.stderr, flush=True)
                if not self.retry_available or not error.transient or time.monotonic() + 1 >= deadline:
                    raise
                self.retry_available = False
            except TimeoutError:
                print(f"Bilibili recall model: {stage} attempt {attempt} timeout", file=sys.stderr, flush=True)
                failure = FishError("model_timeout")
                failure.recall_stage = stage
                raise failure from None
            except FishError as error:
                error.recall_stage = stage
                # Includes malformed provider output and locally rejected input; never print the body.
                print(f"Bilibili recall model: {stage} attempt {attempt} rejected", file=sys.stderr, flush=True)
                raise


MODEL_TIMEOUT = 240
RESPONSE_LIMIT = 256 * 1024


def model_endpoint(config):
    if not isinstance(config, dict) or config.keys() != {"baseUrl", "model", "apiKey"}:
        raise FishError("model_required")
    base, name, key = (config[field] for field in ("baseUrl", "model", "apiKey"))
    if (not isinstance(base, str) or not 1 <= len(base) <= 512 or not base.isascii()
            or re.search(r"[\s\x00-\x1f\x7f\\?#]", base)
            or not isinstance(name, str) or not name.strip() or len(name) > 128
            or not isinstance(key, str) or not re.fullmatch(r"[!-~]{0,2048}", key)):
        raise FishError("model_required")
    try:
        parsed = urlsplit(base)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname
                or parsed.username is not None or parsed.password is not None or parsed.port == 0):
            raise ValueError()
    except ValueError:
        raise FishError("model_required") from None
    path = parsed.path.rstrip("/")
    if not path.endswith("/chat/completions"):
        path += "/chat/completions"
    return parsed, path


def final_json(content):
    if not isinstance(content, str) or len(content) > RESPONSE_LIMIT:
        raise FishError("model_response")
    text = content.strip()
    if text.startswith("<think>"):
        _, end, text = text.partition("</think>")
        if not end:
            raise FishError("model_response")
        text = text.strip()
    if text.startswith("```"):
        match = re.fullmatch(r"```(?:json)?\s*([\s\S]*?)\s*```", text, re.IGNORECASE)
        if not match:
            raise FishError("model_response")
        text = match[1]
    try:
        result = json.loads(text)
    except (ValueError, RecursionError):
        raise FishError("model_response") from None
    if not isinstance(result, dict):
        raise FishError("model_response")
    return result


def _user_content(material, images):
    text = json.dumps(material, ensure_ascii=False, separators=(",", ":"))
    if images is None:
        return text
    if not isinstance(images, list) or not 1 <= len(images) <= 3:
        raise FishError("bili_material_unavailable")
    parts = [{"type": "text", "text": text}]
    positions = material.get("frames")
    if not isinstance(positions, list) or len(positions) != len(images):
        raise FishError("bili_material_unavailable")
    for position, picture in zip(positions, images):
        if (not isinstance(picture, bytes) or not 4 < len(picture) <= 96 * 1024
                or not picture.startswith(b"\xff\xd8") or not picture.endswith(b"\xff\xd9")):
            raise FishError("bili_material_unavailable")
        url = "data:image/jpeg;base64," + base64.b64encode(picture).decode("ascii")
        parts.append({"type": "text", "text": json.dumps(position, separators=(",", ":"))})
        parts.append({"type": "image_url", "image_url": {"url": url}})
    return parts


def _image_rejection(status, error):
    if status == 415:
        return True
    if status not in (400, 422):
        return False
    try:
        fields = " ".join(error[k] for k in ("code", "type", "message") if isinstance(error.get(k), str)).lower()
        return (any(word in fields for word in ("image", "vision", "multimodal", "图片"))
                and any(word in fields for word in ("not support", "unsupported", "does not", "not allowed",
                                                    "invalid image", "not accept", "不支持")))
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return False


def _complete(config, instruction, material, images=None, structured_text=False, timeout=None, reduced=False):
    endpoint, path = model_endpoint(config)
    if images is not None and endpoint.hostname == "api.deepseek.com" and config["model"] == "deepseek-v4-pro":
        raise FishError("model_vision_unavailable")
    constructor = http.client.HTTPSConnection if endpoint.scheme == "https" else http.client.HTTPConnection
    timeout = MODEL_TIMEOUT if timeout is None else min(MODEL_TIMEOUT, timeout)
    connection = constructor(endpoint.hostname, endpoint.port, timeout=timeout)
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if config["apiKey"]:
        headers["Authorization"] = "Bearer " + config["apiKey"]
    messages = [{"role": "system", "content": instruction},
                {"role": "user", "content": _user_content(material, images)}]
    request = {"model": config["model"], "messages": messages, "stream": False, "max_tokens": 4096}
    if (images is not None or structured_text) and endpoint.scheme == "https" and endpoint.hostname == "api.deepseek.com":
        request.update(thinking={"type": "disabled"}, response_format={"type": "json_object"})
        if structured_text:
            request["max_tokens"] = 6144
    if reduced:
        request["max_tokens"] = 2048
    payload = json.dumps(request, ensure_ascii=False).encode("utf-8")
    deadline = time.monotonic() + timeout
    timer = None
    phase = "connect"
    try:
        connection.connect()
        transport = connection.sock
        def stop():
            try:
                transport.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        timer = threading.Timer(max(0, deadline - time.monotonic()), stop)
        timer.daemon = True
        timer.start()
        phase = "send"
        connection.request("POST", path, payload, headers)
        phase = "receive"
        with connection.getresponse() as response:
            if response.status != 200:
                error = None
                if response.status in (400, 413, 422):
                    try:
                        error = json.loads(response.read(8193)).get("error")
                    except (ValueError, AttributeError, RecursionError):
                        pass
                    if exceeded(error):
                        raise ContextLimit(response.status)
                if images is not None and _image_rejection(response.status, error):
                    raise ProviderFailure("model_vision_unavailable", "http", response.status)
                code = {401: "model_auth", 403: "model_auth", 402: "model_quota", 429: "model_rate_limited",
                        408: "model_timeout", 504: "model_timeout"}.get(response.status, "model_unavailable")
                raise ProviderFailure(code, "http", response.status, transient=response.status in (502,503,504))
            raw = response.read(RESPONSE_LIMIT + 1)
        if time.monotonic() >= deadline:
            raise FishError("model_timeout")
        if len(raw) > RESPONSE_LIMIT:
            raise FishError("model_response")
        body = json.loads(raw)
        if isinstance(body, dict) and exceeded(body.get("error")):
            raise ContextLimit(200)
        choice = body["choices"][0]
        message = choice["message"]
        if choice.get("finish_reason") == "length":
            raise ReplyError("output_limit")
        if choice.get("finish_reason") not in (None, "stop") or message.get("tool_calls") or message.get("refusal"):
            raise ReplyError("unfinished_or_refused", retryable=False)
        # Some providers put their reasoning in a separate reasoning_content field.
        return final_json(message["content"])
    except (OSError, http.client.HTTPException) as error:
        code = "model_timeout" if isinstance(error, TimeoutError) or time.monotonic() >= deadline else "model_unavailable"
        # connect() is explicit. From the first request() byte onwards, an unacknowledged POST may already be billed.
        transient = phase == "connect" and (isinstance(error, (ConnectionError, TimeoutError))
                    or getattr(error, "errno", None) in (errno.ENETUNREACH, errno.EHOSTUNREACH,
                                                          errno.ETIMEDOUT, socket.EAI_AGAIN))
        raise ProviderFailure(code, phase, transient=transient) from None
    except (KeyError, IndexError, UnicodeError, TypeError, ValueError, AttributeError, RecursionError):
        raise FishError("model_response") from None
    finally:
        if timer is not None:
            timer.cancel()
        connection.close()


async def complete(config, instruction, material, images=None, *, timeout=None):
    return await asyncio.to_thread(_complete, config, instruction, material, images, timeout=timeout)


async def complete_json(config, instruction, material, *, timeout=None):
    """Request bounded structured text on diary and relay calls that require JSON."""
    return await asyncio.to_thread(_complete, config, instruction, material, None, True, timeout=timeout)


async def retry_smaller(request, config, instruction, material, deadline, images=None):
    """Only for read operations after the caller has rechecked ownership and reduced the evidence."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise FishError("model_timeout")
    if request in (complete, complete_json):
        return await asyncio.to_thread(_complete, config, instruction, material, images,
                                       request is complete_json, timeout=remaining, reduced=True)
    args = (config, instruction, material)
    return await asyncio.wait_for(request(*args, images) if images is not None else request(*args), remaining)
