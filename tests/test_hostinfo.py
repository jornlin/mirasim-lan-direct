import socket
import threading
import unittest

from mld import hostinfo


class _Server:
    """A tiny TCP server: answers a WebSocket upgrade, or just accepts."""

    def __init__(self, respond: bool):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self.respond = respond
        self._stop = False
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        while not self._stop:
            try:
                self.sock.settimeout(0.2)
                conn, _ = self.sock.accept()
            except OSError:
                continue
            try:
                conn.recv(1024)
                if self.respond:
                    conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\n\r\n")
            except OSError:
                pass
            finally:
                conn.close()

    def close(self):
        self._stop = True
        try:
            self.sock.close()
        except OSError:
            pass

    @property
    def origin(self):
        return "http://127.0.0.1:%d" % self.port


class HostInfoTests(unittest.TestCase):
    def test_reachable_requires_an_http_response(self):
        srv = _Server(respond=True)
        try:
            self.assertTrue(hostinfo.reachable(srv.origin, timeout=1.0))
        finally:
            srv.close()

    def test_tcp_only_is_not_reachable(self):
        # A transparent proxy/TUN accepts the SYN but never answers.
        srv = _Server(respond=False)
        try:
            self.assertFalse(hostinfo.reachable(srv.origin, timeout=0.5))
        finally:
            srv.close()

    def test_choose_origin_skips_a_dead_tunnel(self):
        dead = _Server(respond=False)
        good = _Server(respond=True)
        try:
            hosts = ["127.0.0.1:%d" % dead.port, "127.0.0.1:%d" % good.port]
            self.assertEqual(hostinfo.choose_origin(hosts), good.origin)
        finally:
            dead.close()
            good.close()


if __name__ == "__main__":
    unittest.main()
