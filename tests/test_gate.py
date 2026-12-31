"""The address switch by itself, against two tiny servers. python3 -m unittest discover tests   (needs node on PATH; a few seconds)"""
import http.client, http.server, json, os, pathlib, shutil, socket, subprocess, threading, time, unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
NODE = shutil.which("node") or str(pathlib.Path(os.environ.get("LAB", ROOT.parent / "lab")) / "node24/bin/node")


def free_ports(n):
    """Ports nobody uses right now, so that two test runs don't meet."""
    s = [socket.create_server(("127.0.0.1", 0)) for _ in range(n)]
    try: return [x.getsockname()[1] for x in s]
    finally: [x.close() for x in s]


PUB, ADM, A, B = free_ports(4)


def server(port, name, got):
    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["content-length"]))
            time.sleep(0.5 if b"slow" in body else 0)
            got.append(body.decode())
            self.send_response(200); self.send_header("content-length", "1"); self.end_headers()
            self.wfile.write(name)
        def do_GET(self):   # 20 MB, more than any buffer on the way holds
            if self.path == "/stream":
                self.send_response(200); self.send_header("content-type", "text/event-stream"); self.end_headers()
                try:
                    while True: self.wfile.write(b":\n\n"); time.sleep(0.05)
                except OSError: return
            self.send_response(200); self.send_header("content-length", str(20 << 20)); self.end_headers()
            for _ in range(20): self.wfile.write(b"x" * (1 << 20))
        def log_message(self, *a): pass
    s = http.server.ThreadingHTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


def ask(body, timeout=10):
    c = http.client.HTTPConnection("127.0.0.1", PUB, timeout=timeout)
    c.request("POST", "/", body)
    r = c.getresponse()
    try: return r.status, r.read()
    finally: c.close()


def admin(path, method="POST"):
    c = http.client.HTTPConnection("127.0.0.1", ADM, timeout=5)
    c.request(method, path)
    try: return json.loads(c.getresponse().read())
    finally: c.close()


class Gate(unittest.TestCase):
    def setUp(self):
        self.a, self.b = [], []
        self.servers = [server(A, b"A", self.a), server(B, b"B", self.b)]
        self.p = subprocess.Popen([NODE, ROOT / "move/gate.js", str(PUB), str(ADM), str(A)], env={**os.environ, "HOLD_MAX_MS": "1500"})
        for _ in range(100):
            try: admin("/status", "GET"); break
            except OSError: time.sleep(0.05)

    def tearDown(self):
        self.p.kill(); self.p.wait()
        for s in self.servers: s.shutdown(); s.server_close()

    def test_held_requests_go_to_the_new_server_once(self):
        self.assertEqual(ask("1"), (200, b"A"))
        admin("/hold")
        out = []
        ts = [threading.Thread(target=lambda i=i: out.append(ask(f"held{i}"))) for i in range(20)]
        [t.start() for t in ts]
        time.sleep(0.4)
        self.assertEqual(admin("/status", "GET")["held"], 20)
        self.assertEqual((self.a, self.b), (["1"], []))
        admin(f"/target?port={B}"); admin("/open")
        [t.join() for t in ts]
        self.assertEqual(out, [(200, b"B")] * 20)
        self.assertEqual(sorted(self.b), sorted(f"held{i}" for i in range(20)))

    def test_running_requests_finish_on_the_old_server(self):
        out = []
        t = threading.Thread(target=lambda: out.append(ask("slow"))); t.start()
        time.sleep(0.15)
        admin("/hold"); admin(f"/target?port={B}")
        self.assertEqual(admin("/status", "GET")["inFlight"], 1)
        t.join()
        self.assertEqual(out, [(200, b"A")])
        self.assertEqual(admin("/status", "GET")["inFlight"], 0)

    def test_a_write_counts_as_running_after_its_sender_left(self):
        c = http.client.HTTPConnection("127.0.0.1", PUB)
        c.request("POST", "/", "slow"); time.sleep(0.15); c.close(); time.sleep(0.1)
        self.assertEqual(admin("/status", "GET")["inFlight"], 1)
        time.sleep(0.6)
        self.assertEqual(admin("/status", "GET")["inFlight"], 0)
        self.assertEqual(self.a, ["slow"])

    def test_an_upload_that_broke_off_does_not_count_forever(self):
        c = http.client.HTTPConnection("127.0.0.1", PUB)
        c.putrequest("POST", "/"); c.putheader("content-length", "100000"); c.endheaders(b"only the start")
        time.sleep(0.2)
        self.assertEqual(admin("/status", "GET")["inFlight"], 1)
        c.close(); time.sleep(0.2)
        self.assertEqual(admin("/status", "GET")["inFlight"], 0)
        self.assertEqual(ask("next"), (200, b"A"))

    def test_a_download_that_broke_off_does_not_count_forever(self):
        s = socket.create_connection(("127.0.0.1", PUB))
        s.sendall(b"GET / HTTP/1.1\r\nhost: x\r\n\r\n"); s.recv(1000)
        time.sleep(0.3)
        self.assertEqual(admin("/status", "GET")["inFlight"], 1)
        s.close(); time.sleep(0.7)
        self.assertEqual(admin("/status", "GET")["inFlight"], 0)

    def test_an_open_tab_does_not_hold_up_a_move_and_is_let_go_at_the_switch(self):
        s = socket.create_connection(("127.0.0.1", PUB), timeout=5)
        s.sendall(b"GET /stream HTTP/1.1\r\nhost: x\r\n\r\n"); s.recv(1000)
        state = admin("/status", "GET")
        self.assertEqual((state["inFlight"], state["streams"]), (0, 1))
        admin(f"/target?port={B}")
        while s.recv(1000): pass   # ends, or the timeout fails the test
        self.assertEqual(admin("/status", "GET")["streams"], 0)

    def test_a_visitor_who_left_while_waiting_is_not_sent_on(self):
        admin("/hold")
        c = http.client.HTTPConnection("127.0.0.1", PUB)
        c.request("POST", "/", "gone"); time.sleep(0.2); c.close(); time.sleep(0.2)
        admin("/open"); time.sleep(0.3)
        self.assertEqual(self.a, [])

    def test_waiting_ends(self):
        admin("/hold")
        self.assertEqual(ask("x")[0], 503)
        self.assertEqual(admin("/status", "GET")["held"], 0)
        self.assertEqual(self.a, [])


if __name__ == "__main__":
    unittest.main()
