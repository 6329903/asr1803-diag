"""Device-network connectivity probe tests (Task 10).

Real loopback sockets are used instead of mocks: the probe must discover the
PC's source address for the device route (UDP ``connect``, no traffic), bind
the TCP probe to that address, and then reach the target. The probe must never
raise; failures become ``ok=False`` with a Chinese reason.
"""

import socket
import threading
import unittest
from unittest import mock

from asr1803_diag.server import probe_device_network


class LoopbackTcpServer:
    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self.peers = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        self.sock.settimeout(0.2)
        while not self._stop.is_set():
            try:
                conn, addr = self.sock.accept()
            except (socket.timeout, OSError):
                continue
            self.peers.append(addr)
            conn.close()

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=2)
        self.sock.close()


class ConnectivityProbeTest(unittest.TestCase):
    def test_probe_succeeds_on_loopback_and_uses_local_source(self):
        server = LoopbackTcpServer()
        try:
            result = probe_device_network(
                "http://127.0.0.1:80", f"127.0.0.1:{server.port}", 2000
            )
        finally:
            server.stop()
        self.assertTrue(result["ok"])
        self.assertIsInstance(result["ms"], int)
        self.assertGreaterEqual(result["ms"], 0)
        self.assertEqual(result["reason"], "")
        self.assertEqual(len(server.peers), 1)
        self.assertEqual(server.peers[0][0], "127.0.0.1")

    def test_probe_reports_refused_port(self):
        hold = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        hold.bind(("127.0.0.1", 0))
        port = hold.getsockname()[1]
        hold.close()
        result = probe_device_network(
            "http://127.0.0.1:80", f"127.0.0.1:{port}", 1000
        )
        self.assertFalse(result["ok"])
        self.assertTrue(result["reason"])

    def test_probe_never_raises_on_bad_input(self):
        result = probe_device_network("not-a-url", "bad-target", 100)
        self.assertFalse(result["ok"])
        self.assertIn("reason", result)
        self.assertIsInstance(result["ms"], int)

    def test_probe_uses_device_route_address_for_routed_device(self):
        # Device behind a router: 192.168.1.1 is not on the PC's own subnet
        # (the PC sits on the router's 192.168.10.x Wi-Fi), yet it is reachable
        # through the router. The probe binds to the local address of the
        # route to the device instead of requiring a direct/same-subnet link.
        server = LoopbackTcpServer()
        try:
            with mock.patch(
                "asr1803_diag.server._local_address_for", return_value="127.0.0.1"
            ) as local:
                result = probe_device_network(
                    "http://192.168.1.1", f"127.0.0.1:{server.port}", 2000
                )
        finally:
            server.stop()
        self.assertTrue(result["ok"], result)
        local.assert_called_once_with("192.168.1.1", 80)
        self.assertEqual(server.peers[0][0], "127.0.0.1")


if __name__ == "__main__":
    unittest.main()
