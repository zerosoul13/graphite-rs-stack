from __future__ import annotations

import pickle
import struct
import time
import unittest

from conformance.transport import encode_ingest, send_tcp
from tests.helpers import TcpSink


class TransportTests(unittest.TestCase):
    def test_encode_plaintext_points_and_non_finite(self) -> None:
        step = {
            "protocol": "plaintext",
            "points": [
                {"metric": "a.b", "offset": -60, "value": 1.5},
                {"metric": "a.c", "offset": 0, "value": "nan"},
            ],
        }
        payload = encode_ingest(step, 1000).decode("utf-8")
        self.assertEqual(payload, "a.b 1.5 940\na.c NaN 1000\n")

    def test_encode_plaintext_raw_base_substitution(self) -> None:
        step = {"protocol": "plaintext", "raw": ["m 1 {base-120}", "bad line"]}
        payload = encode_ingest(step, 1000).decode("utf-8")
        self.assertEqual(payload, "m 1 880\nbad line\n")

    def test_encode_pickle_frames_protocol_two_payload(self) -> None:
        step = {
            "protocol": "pickle",
            "pickle_protocol": 2,
            "points": [{"metric": "m", "offset": -60, "value": 2.5}],
        }
        payload = encode_ingest(step, 1000)
        length = struct.unpack("!L", payload[:4])[0]
        self.assertEqual(length, len(payload) - 4)
        decoded = pickle.loads(payload[4:])
        self.assertEqual(decoded, [("m", (940, 2.5))])

    def test_send_tcp_delivers_complete_payload(self) -> None:
        sink = TcpSink()
        try:
            send_tcp({"host": "127.0.0.1", "port": sink.port}, b"line one\nline two\n")
            deadline = time.monotonic() + 2.0
            while not sink.messages and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(sink.messages, [b"line one\nline two\n"])
        finally:
            sink.close()


if __name__ == "__main__":
    unittest.main()
