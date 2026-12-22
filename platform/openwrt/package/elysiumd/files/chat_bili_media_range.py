"""Expose one already-authorized CDN object as a seekable, byte-budgeted localhost resource."""
from contextlib import contextmanager
import http.client
from http.server import BaseHTTPRequestHandler, HTTPServer
import re
import secrets
import socket
import threading
import time

from chat_bili_material import MaterialError


BLOCK = 512 * 1024
RANGE_TIMEOUT = 45
MAX_OBJECT = 8 * 1024 ** 3


@contextmanager
def https_get(host, path, headers, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise MaterialError("bili_network")
    connection = http.client.HTTPSConnection(host, timeout=min(remaining, 8))
    timer = None
    try:
        connection.connect()
        transport = connection.sock
        def stop_reading():
            try:
                transport.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError()
        timer = threading.Timer(remaining, stop_reading)
        timer.daemon = True
        timer.start()
        connection.request("GET", path, headers=headers)
        with connection.getresponse() as response:
            yield response
            if time.monotonic() >= deadline:
                raise TimeoutError()
    except (OSError, http.client.HTTPException):
        raise MaterialError("bili_network") from None
    finally:
        if timer is not None:
            timer.cancel()
        connection.close()


def cdn_range(address, referer, start, end, size, deadline):
    headers = {"Referer": referer, "User-Agent": "Mozilla/5.0", "Range": f"bytes={start}-{end}",
               "Accept-Encoding": "identity"}
    with https_get(*address, headers, deadline) as response:
        if (response.status != 206 or response.getheader("Content-Range") != f"bytes {start}-{end}/{size}"
                or response.getheader("Content-Encoding", "identity").lower() != "identity"):
            raise MaterialError()
        length = end + 1 - start
        if response.length is not None and response.length != length:
            raise MaterialError()
        body = response.read(length + 1)
        if len(body) != length:
            raise MaterialError()
        return body


class RangeSource:
    def __init__(self, addresses, size, referer, budget, deadline, fetch):
        self.addresses, self.size, self.referer = addresses, size, referer
        self.remaining, self.deadline, self.fetch = budget, deadline, fetch
        self.blocks = {}
        self.error = None

    def block(self, index):
        if self.error:
            raise self.error
        if index in self.blocks:
            return self.blocks[index]
        start = index * BLOCK
        end = min(self.size, start + BLOCK) - 1
        length = end + 1 - start
        for address in self.addresses:
            if time.monotonic() >= self.deadline or self.remaining < length:
                break
            self.remaining -= length  # Charge the full request even if the CDN fails mid-response.
            try:
                body = self.fetch(address, self.referer, start, end, self.size, self.deadline)
            except MaterialError as error:
                if error.code == "bili_network" and not self.blocks and address != self.addresses[-1]:
                    continue
                self.error = error
                raise
            if len(body) != length:
                break
            self.addresses = [address]  # All later ranges must come from that same signed object.
            self.blocks[index] = body
            return body
        self.error = MaterialError()
        raise self.error


class RangeHandler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(2)
        self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 32768)

    def log_message(self, *_):
        pass

    def do_HEAD(self):
        self.serve_media(False)

    def do_GET(self):
        self.serve_media(True)

    def serve_media(self, send_body):
        source = self.server.source
        if self.path != self.server.media_path or self.headers.get("Host") != self.server.authority:
            self.send_error(404)
            return
        raw = self.headers.get("Range")
        start, end = 0, source.size - 1
        if raw is not None:
            match = re.fullmatch(r"bytes=([0-9]{1,12})-([0-9]{0,12})", raw)
            if not match:
                self.send_error(416)
                return
            start = int(match[1])
            if match[2]:
                end = min(end, int(match[2]))
            if start > end:
                self.send_error(416)
                return
        self.send_response(206 if raw else 200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        if raw:
            self.send_header("Content-Range", f"bytes {start}-{end}/{source.size}")
        self.send_header("Content-Length", str(end + 1 - start))
        self.end_headers()
        if not send_body:
            return
        try:
            while start <= end and not self.server.closing.is_set():
                block = source.block(start // BLOCK)
                offset = start % BLOCK
                length = min(len(block) - offset, end + 1 - start)
                self.wfile.write(memoryview(block)[offset:offset + length])
                start += length
        except (MaterialError, OSError):
            # Closing an in-progress GET is how the decoder seeks to another MP4 range.
            self.close_connection = True


class MediaServer(HTTPServer):
    client = None

    def get_request(self):
        self.client, peer = super().get_request()
        return self.client, peer

    def handle_error(self, *args):
        # Early client disconnects are ordinary seeks. Never log a private resource URL.
        pass


@contextmanager
def local_media(addresses, size, referer, budget, *, fetch=cdn_range):
    if type(size) is not int or not 0 < size <= MAX_OBJECT or not addresses:
        raise MaterialError()
    deadline = time.monotonic() + RANGE_TIMEOUT
    source = RangeSource(addresses, size, referer, budget, deadline, fetch)
    with MediaServer(("127.0.0.1", 0), RangeHandler) as server:
        server.authority = f"127.0.0.1:{server.server_port}"
        server.media_path = "/" + secrets.token_hex(24)
        server.source, server.closing = source, threading.Event()
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            try:
                yield f"http://{server.authority}{server.media_path}", deadline
            except MaterialError:
                if source.error:
                    raise source.error
                raise
            if source.error:
                raise source.error
        finally:
            server.closing.set()
            if server.client is not None:
                try:
                    server.client.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            server.shutdown()
            thread.join()
