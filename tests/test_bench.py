import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from tokrate.bench import one_request, run
from tests.fakeserver import make_server, stop, url_of


def _make_raw_sse_server(events):
    class _RawHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get("content-length", 0) or 0)
            self.rfile.read(length)
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.end_headers()
            for line in events:
                self.wfile.write(line)
            self.wfile.flush()

    server = ThreadingHTTPServer(("127.0.0.1", 0), _RawHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class TestRun(unittest.TestCase):
    def test_measures_against_a_streaming_server(self):
        srv = make_server(tokens=6, delay=0.002)
        try:
            s = run(url_of(srv), model="m", prompt="hi", max_tokens=16, n=4, concurrency=2)
            self.assertEqual(s.ok, 4)
            self.assertEqual(s.failed, 0)
            self.assertEqual(s.tokens_total, 24)  # 6 tokens x 4 requests
            self.assertEqual(len(s.ttfts), 4)
            self.assertTrue(all(t > 0 for t in s.ttfts))
            st = s.stats()
            self.assertEqual(st["tokens_total"], 24)
            self.assertIsNotNone(st["throughput_tok_s"])
            self.assertIsNotNone(st["ttft_ms"])
        finally:
            stop(srv)

    def test_counts_deltas_when_no_usage(self):
        srv = make_server(tokens=5, delay=0.001, send_usage=False)
        try:
            r = one_request(url_of(srv), {"model": "m", "messages": [], "stream": True}, {}, 10.0)
            self.assertTrue(r.ok)
            self.assertEqual(r.tokens, 5)  # fallback: counted the content deltas
        finally:
            stop(srv)

    def test_http_error_is_a_failure(self):
        srv = make_server(status=500)
        try:
            s = run(url_of(srv), model="m", prompt="hi", n=2, concurrency=1)
            self.assertEqual(s.ok, 0)
            self.assertEqual(s.failed, 2)
            self.assertTrue(s.errors)
        finally:
            stop(srv)

    def test_connection_failure(self):
        s = run("http://127.0.0.1:1/v1/chat/completions", model="m", prompt="hi", n=3, concurrency=3, timeout=2)
        self.assertEqual(s.ok, 0)
        self.assertEqual(s.failed, 3)
        self.assertTrue(s.errors)

    def test_sse_ignores_non_dict_json_payloads(self):
        events = [
            b"data: null\n\n",
            b"data: [1, 2, 3]\n\n",
            b'data: {"usage": "bad", "choices": "bad"}\n\n',
            b'data: {"choices": [null, "bad", {"delta": "bad"}]}\n\n',
            b'data: {"choices": [{"delta": {"content": "ok"}}]}\n\n',
            b'data: {"usage": {"completion_tokens": 3}, "choices": []}\n\n',
            b"data: [DONE]\n\n",
        ]
        srv = _make_raw_sse_server(events)
        try:
            r = one_request(url_of(srv), {"model": "m", "messages": [], "stream": True}, {}, 10.0)
            self.assertTrue(r.ok)
            self.assertEqual(r.tokens, 3)
            self.assertIsNotNone(r.ttft)
        finally:
            stop(srv)

    def test_invalid_url_and_connection_errors_return_failure_result(self):
        for bad_url in [
            "http://127.0.0.1:notaport/v1/chat/completions",
            "http://[invalid-ipv6/v1/chat/completions",
            "ftp://example.com/v1/chat/completions",
            "http:///no-host",
        ]:
            r = one_request(bad_url, {"model": "m"}, {}, 1.0)
            self.assertFalse(r.ok)
            self.assertTrue(r.error)

        with mock.patch("tokrate.bench._connection", side_effect=TypeError("bad conn")):
            r = one_request("http://127.0.0.1:8080/v1/chat/completions", {"model": "m"}, {}, 1.0)
            self.assertFalse(r.ok)
            self.assertIn("bad conn", r.error)


if __name__ == "__main__":
    unittest.main()
