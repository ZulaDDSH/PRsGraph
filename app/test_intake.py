import hashlib
import hmac
import json
import socket
import threading
import time
import unittest
from unittest import mock

from test_mcp_http import SECRET, TOKENS, Served
import intake
import mcp_http
import pr_review as pr

HOOK_SECRET = "hook-secret-value"
SHAPED = "sha256=" + "0" * 64


class Source:
    """A body that is always there, and records how much of it was asked for."""
    def __init__(self):
        self.sizes = []

    def read1(self, size):
        self.sizes.append(min(size, 65536))
        return b"x" * self.sizes[-1]

    def read(self, size):
        self.sizes.append(size)
        return b"x" * size


class Intake(Served):
    def setUp(self):
        super().setUp()
        secrets = {"proxy-secret": SECRET, "github-webhook-secret": HOOK_SECRET}
        patcher = mock.patch.object(pr, "read_secret", lambda name: secrets.get(name, ""))
        patcher.start()
        self.addCleanup(patcher.stop)

    def hook(self, headers):
        handler = pr.Handler.__new__(pr.Handler)
        handler.headers, handler.rfile, handler.close_connection = headers, Source(), False
        handler.connection = mock.Mock()
        replies = []
        handler.reply = lambda code, payload: replies.append(code)
        handler.hook()
        return replies[0], sum(handler.rfile.sizes), handler.close_connection

    def test_a_large_delivery_without_a_well_formed_signature_is_never_read(self):
        for signature in (None, "sha256=0", "sha1=" + "0" * 40, "sha256=" + "G" * 64, SHAPED + "0"):
            headers = {"Content-Length": "1000000", **({"X-Hub-Signature-256": signature} if signature else {})}
            self.assertEqual(self.hook(headers), (401, 0, True), signature)
        self.assertEqual(self.hook({"Content-Length": "1000000", "X-Hub-Signature-256": SHAPED}), (401, 1000000, False))

    def test_only_so_many_deliveries_are_read_at_once(self):
        headers = {"Content-Length": "100000", "X-Hub-Signature-256": SHAPED}
        with mock.patch.object(intake, "HOOK_SLOTS", threading.BoundedSemaphore(1)), mock.patch.object(intake, "SLOT_WAIT", 0, create=True):
            self.assertEqual(self.hook(headers)[0], 401)
            self.assertEqual(self.hook(headers)[0], 401)
            intake.HOOK_SLOTS.acquire()
            self.assertEqual(self.hook(headers), (503, 0, True))
            self.assertEqual(self.hook({**headers, "Content-Length": str(intake.CHUNK)}), (401, intake.CHUNK, False))

    def raw(self, path, headers, sent=b"", trickle=0):
        lines = [f"POST {path} HTTP/1.1", "Host: x", "Content-Length: 100", *(f"{k}: {v}" for k, v in headers.items())]
        with socket.create_connection(("127.0.0.1", self.port), timeout=0.1) as conn:
            conn.sendall(("\r\n".join(lines) + "\r\n\r\n").encode() + sent)
            end = time.monotonic() + 4
            while time.monotonic() < end:
                try:
                    reply = conn.recv(4096)
                    return int(reply.split()[1]) if reply else 0
                except TimeoutError:
                    if trickle:
                        trickle -= 1
                        conn.sendall(b"x")
        return None

    def test_a_body_that_stalls_is_a_408_and_no_logs_page_entry(self):
        with mock.patch.object(pr.Handler, "timeout", 0.5), mock.patch.object(pr.errorlog, "report") as report:
            self.assertEqual(self.raw("/review/hook", {"X-Hub-Signature-256": SHAPED}, b"abc"), 408)
            self.assertEqual(self.raw("/review/mcp", {"X-Review-Proxy": SECRET, "Authorization": "Bearer " + TOKENS["member"]}, b"{"), 408)
        report.assert_not_called()

    def test_a_body_that_trickles_is_dropped_at_the_deadline(self):
        with mock.patch.object(intake, "DEADLINE", 0.4):
            self.assertEqual(self.raw("/review/hook", {"X-Hub-Signature-256": SHAPED}, trickle=30), 408)
            self.assertEqual(self.raw("/review/mcp", {"X-Review-Proxy": SECRET, "Authorization": "Bearer " + TOKENS["member"]}, trickle=30), 408)

    def refused(self, token=None, length=None):
        length = mcp_http.MAX_BODY if length is None else length
        source = Source()
        headers = {"Content-Length": str(length), **({"Authorization": "Bearer " + TOKENS[token]} if token else {})}
        return mcp_http.serve("POST", headers, source)[0], source.sizes

    def test_a_caller_who_is_not_signed_in_gets_only_a_small_part_of_the_body_read(self):
        status, sizes = self.refused()
        self.assertEqual((status, sum(sizes), max(sizes)), (401, mcp_http.MAX_BODY, 65536))
        status, sizes = self.refused("member", mcp_http.MAX_BODY + 1)
        self.assertEqual((status, sum(sizes)), (413, 1 << 20))

    def test_only_so_many_refused_bodies_are_read_at_once(self):
        with mock.patch.object(intake, "DRAIN_SLOTS", threading.BoundedSemaphore(1)):
            self.assertEqual(sum(self.refused()[1]), mcp_http.MAX_BODY)
            intake.DRAIN_SLOTS.acquire()
            self.assertEqual(self.refused(), (401, []))
            self.assertEqual(self.refused("member", mcp_http.MAX_BODY + 1)[0], 413)

    def ping(self, size=1):
        body = json.dumps({"zen": "x" * size}).encode()
        headers = {"X-GitHub-Event": "ping", "X-Hub-Signature-256": "sha256=" + hmac.new(HOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()}
        return self.request(raw=body, headers=headers, secret=None, path="/review/hook")[0]

    def test_a_signed_delivery_still_gets_through(self):
        self.assertEqual(self.ping(), 200)

    def stall(self, length, headers):
        entered, read = [], intake.read

        def counted(rfile, size):
            entered.append(size)
            return read(rfile, size)

        patcher = mock.patch.object(intake, "read", counted)
        patcher.start()
        self.addCleanup(patcher.stop)
        lines = ["POST /review/hook HTTP/1.1", "Host: x", f"Content-Length: {length}", *(f"{k}: {v}" for k, v in headers.items())]
        for _ in range(16):
            conn = socket.create_connection(("127.0.0.1", self.port))
            self.addCleanup(conn.close)
            conn.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        end = time.monotonic() + 5
        while len(entered) < 16 and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual(len(entered), 16)

    def test_stalled_small_requests_do_not_shut_out_a_signed_delivery(self):
        self.stall(100, {})
        self.assertEqual(self.ping(), 200)

    def test_stalled_large_requests_do_not_shut_out_a_small_signed_delivery(self):
        self.stall(100_000, {"X-Hub-Signature-256": SHAPED})
        self.assertEqual(self.ping(), 200)

    def test_a_large_signed_delivery_waits_out_stalled_large_requests(self):
        self.stall(100_000, {"X-Hub-Signature-256": SHAPED})
        self.assertEqual(self.ping(100_000), 200)


if __name__ == "__main__":
    unittest.main()
