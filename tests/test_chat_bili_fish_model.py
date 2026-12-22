"""Exercise only the authorized model origin; embedded replies simulate the provider."""
import http.client
import asyncio
import base64
import json
from pathlib import Path
import socket
import sys
import threading
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

FILES = Path(__file__).resolve().parents[1] / "platform/openwrt/package/elysiumd/files"
sys.path.insert(0, str(FILES))
import chat_bili_fish_model as model


class ModelTests(unittest.TestCase):
    def setUp(self):
        self.config = {"baseUrl": "https://model.test/v1/", "apiKey": "secret-test-header", "model": "test"}

    def exchange(self, status, body, prefix=b"", images=None, structured=False):
        client, peer = socket.socketpair()
        with client, peer:
            conn = http.client.HTTPConnection("model.test")
            conn.connect = lambda: setattr(conn, "sock", client)
            connection = "HTTPConnection" if self.config["baseUrl"].startswith("http:") else "HTTPSConnection"
            package = "chat_bili_fish_model.http.client." + connection
            received = []
            def serve():
                with peer.makefile("rb") as stream:
                    lines = []
                    until = b""
                    while until != b"\r\n":
                        until = stream.readline(4096)
                        if not until:
                            return
                        lines.append(until)
                    n = next(int(line.split(b":", 1)[1]) for line in lines if line.lower().startswith(b"content-length:"))
                    received.extend((b"".join(lines), stream.read(n)))
                headers = b"Content-Length: " + str(len(body)).encode() + b"\r\nConnection: close\r\n"
                try:
                    peer.sendall(b"HTTP/1.1 " + str(status).encode() + b" response\r\n" + headers + prefix + b"\r\n" + body)
                except OSError:
                    pass
            thread = threading.Thread(target=serve)
            thread.start()
            try:
                with patch(package, return_value=conn) as transport:
                    material = ({"frames":[{"id":i, "at":i+0.5} for i in range(len(images))]}
                                if images is not None else {"candidates":[]})
                    result = model._complete(self.config, "select", material, images, structured)
                    self.assertEqual(transport.call_count, 1)
            finally:
                client.close()
                thread.join(3)
            return result, received

    def test_only_text_model_origin_and_authorization_header_receive_secrets(self):
        answer = {"choices": [{"message": {"content": '<think>private</think>\n```json\n{"picks":[]}\n```',
                                           "reasoning_content": "private"}, "finish_reason": "stop"}]}
        result, (headers, body) = self.exchange(200, json.dumps(answer).encode())
        self.assertEqual(result, {"picks": []})
        self.assertTrue(headers.startswith(b"POST /v1/chat/completions HTTP/1.1\r\n"))
        self.assertIn(b"Authorization: Bearer secret-test-header\r\n", headers)
        self.assertNotIn(b"Cookie:", headers)
        self.assertNotIn(b"secret-test-header", body)
        self.assertEqual(json.loads(body)["messages"], [{"role": "system", "content": "select"},
                         {"role": "user", "content": '{"candidates":[]}'}])
        self.config.update(baseUrl="http://127.0.0.1:11434/v1/chat/completions", apiKey="")
        _, (headers, _) = self.exchange(200, json.dumps(answer).encode())
        self.assertNotIn(b"Authorization:", headers)
        self.assertTrue(headers.startswith(b"POST /v1/chat/completions "))

    def test_multimodal_wire_preserves_jpeg_bytes_and_reports_image_rejection(self):
        images = [b"\xff\xd8image1\xff\xd9", b"\xff\xd8image2\xff\xd9"]
        body = json.dumps({"choices": [{"message":{"content":"{}"}}]}).encode()
        self.config["baseUrl"] = "https://api.deepseek.com/"
        _, (headers, raw) = self.exchange(200, body, images=images)
        request = json.loads(raw)
        self.assertEqual((request["thinking"], request["response_format"]), ({"type":"disabled"}, {"type":"json_object"}))
        content = request["messages"][1]["content"]
        self.assertEqual(json.loads(content[0]["text"])["frames"], [json.loads(content[i]["text"]) for i in (1,3)])
        self.assertEqual([base64.b64decode(block["image_url"]["url"].split(",")[1], validate=True)
                          for block in content[1:] if block["type"] == "image_url"], images)
        self.assertNotIn(b"Cookie", headers)
        self.config["baseUrl"] = "https://model.test/"
        _, (_, generic) = self.exchange(200, body, images=images)
        self.assertNotIn("thinking", json.loads(generic))
        self.assertNotIn("response_format", json.loads(generic))
        with self.assertRaisesRegex(model.FishError, "model_vision_unavailable"):
            self.exchange(415, b"unsupported", images=images)
        with self.assertRaisesRegex(model.FishError, "model_vision_unavailable"):
            self.exchange(400, b'{"error":{"code":"unsupported_image_input"}}', images=images)
        with self.assertRaisesRegex(model.FishError, "model_unavailable"):
            self.exchange(400, b'{"error":{"code":"context_length_exceeded"}}', images=images)
        refused = {"choices":[{"finish_reason":"content_filter","message":{"content":"{}"}}]}
        with self.assertRaises(model.ReplyError) as caught:
            self.exchange(200, json.dumps(refused).encode(), images=images)
        self.assertFalse(caught.exception.retryable)

    def test_official_structured_text_mode_does_not_change_unrelated_model_calls(self):
        body = json.dumps({"choices":[{"message":{"content":"{}"},"finish_reason":"stop"}]}).encode()
        self.config["baseUrl"] = "https://api.deepseek.com/v1"
        _, (_, raw) = self.exchange(200,body,structured=True)
        request = json.loads(raw)
        self.assertEqual((request["thinking"],request["response_format"],request["max_tokens"]),
                         ({"type":"disabled"},{"type":"json_object"},6144))
        _, (_, raw) = self.exchange(200,body)
        self.assertNotIn("thinking",json.loads(raw))
        self.assertNotIn("response_format",json.loads(raw))
        self.assertEqual(json.loads(raw)["max_tokens"],4096)
        self.config["baseUrl"] = "https://model.test/v1"
        _, (_, raw) = self.exchange(200,body,structured=True)
        self.assertNotIn("thinking",json.loads(raw))
        self.assertNotIn("response_format",json.loads(raw))

    def test_rejects_untrusted_structure_unfinished_reasoning_and_provider_errors(self):
        for content in (None, "ignored", "<think>no end", '{"picks":[]} trailing', '["picks"]',
                        '```xml\n{"picks":[]}\n```'):
            with self.subTest(content=content), self.assertRaisesRegex(model.FishError, "model_response"):
                model.final_json(content)
        for status, code in ((302, "model_unavailable"), (401, "model_auth"), (402, "model_quota"),
                             (429, "model_rate_limited"), (504, "model_timeout")):
            with self.subTest(status=status), self.assertRaisesRegex(model.FishError, "^" + code + "$"):
                self.exchange(status, b"secret-test-header", b"Location: https://other.test/\r\n")
        for value in ({"choices": [{"message": {"reasoning_content": '{"picks":[]}'}}]},
                      {"choices": [{"message": {"content": "{}", "tool_calls": ["tool"]}}]},
                      {"choices": [{"message": {"content": "{}"}, "finish_reason": "length"}]}):
            with self.assertRaisesRegex(model.FishError, "model_response"):
                self.exchange(200, json.dumps(value).encode())
        with self.assertRaisesRegex(model.FishError, "model_response"):
            self.exchange(200, b" " * (model.RESPONSE_LIMIT + 1))

    def test_retryable_gateway_status_and_transport_phase(self):
        for status in (401, 413, 429, 500, 502, 503, 504):
            with self.subTest(status=status), self.assertRaises(model.ProviderFailure) as error:
                self.exchange(status, b"private response")
            self.assertEqual((error.exception.status, error.exception.transient), (status, status in (502,503,504)))
        for phase in ("connect","request","getresponse"):
            conn = Mock()
            getattr(conn, phase).side_effect = ConnectionResetError()
            with patch.object(model.http.client, "HTTPSConnection", return_value=conn), self.assertRaises(model.ProviderFailure) as error:
                model._complete(self.config,"read",{})
            self.assertEqual((error.exception.phase,error.exception.transient),
                             ({"connect":"connect","request":"send","getresponse":"receive"}[phase], phase=="connect"))

    def test_urls_cannot_override_saved_endpoint_with_query_userinfo_or_headers(self):
        for url in ("ftp://other.test/x", "https://user@other.test", "https://example.test/v1?q=secret",
                    "https://example.test/v1#x", "https://example.test:70000", "http://127.0.0.1:0",
                    "https://example.test/\r\nX-test"):
            with self.subTest(url=url), self.assertRaisesRegex(model.FishError, "model_required"):
                model.model_endpoint({**self.config, "baseUrl": url})
        with self.assertRaisesRegex(model.FishError, "model_required"):
            model.model_endpoint({**self.config, "apiKey": "header\r\nother"})

    def test_partial_response_cannot_extend_wall_clock_budget(self):
        client, peer = socket.socketpair()
        with client, peer:
            connection = http.client.HTTPConnection("model.test")
            connection.connect = lambda: setattr(connection, "sock", client)
            peer.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\nConnection: close\r\n\r\n")
            done = threading.Event()
            def drip():
                for _ in range(120):
                    if done.wait(0.025):
                        return
                    try:
                        peer.sendall(b" ")
                    except OSError:
                        return
                peer.shutdown(socket.SHUT_WR)
            thread = threading.Thread(target=drip)
            thread.start()
            try:
                with patch.object(model, "MODEL_TIMEOUT", 0.2), patch(
                        "chat_bili_fish_model.http.client.HTTPSConnection", return_value=connection):
                    start = time.monotonic()
                    with self.assertRaisesRegex(model.FishError, "model_timeout"):
                        model._complete(self.config, "select", {})
                    self.assertLess(time.monotonic() - start, 1.5)
            finally:
                done.set()
                thread.join(3)


class RetryBudgetTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_one_repeat_across_stages_and_denied_recheck_stops_it(self):
        failure = model.ProviderFailure("model_unavailable","http",503,transient=True)
        upstream = AsyncMock(side_effect=[failure,{"seen":True},failure])
        guard = AsyncMock()
        args = ("same-question", b"same-frame")
        budget = model.RecallModelCalls(guard)
        with patch.object(asyncio, "sleep", new_callable=AsyncMock):
            self.assertEqual(await budget.call("image",upstream,*args),{"seen":True})
            with self.assertRaises(model.ProviderFailure):
                await budget.call("audit",upstream,"check")
            guard.assert_awaited_once_with()
            self.assertEqual(upstream.await_count,3)
            self.assertEqual(upstream.await_args_list[0],upstream.await_args_list[1])
            revoked = AsyncMock(side_effect=model.FishError("bili_fish_interrupted"))
            upstream = AsyncMock(side_effect=[failure,{}])
            with self.assertRaisesRegex(model.FishError,"bili_fish_interrupted"):
                await model.RecallModelCalls(revoked).call("reflection",upstream,"check")
            upstream.assert_awaited_once()

    async def test_ambiguous_permanent_and_invalid_outputs_are_not_retried(self):
        for failure in (model.ProviderFailure("model_unavailable","receive"),
                        model.ProviderFailure("model_unavailable","http",413), model.ReplyError("invalid_json")):
            upstream = AsyncMock(side_effect=failure)
            guard = AsyncMock()
            with self.assertRaises(model.FishError):
                await model.RecallModelCalls(guard).call("image",upstream,b"frame")
            upstream.assert_awaited_once()
            guard.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
