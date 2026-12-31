"""Stands in for Slack: writes down every message the background worker sends out. A file <log>.slow with a number in it
makes every answer take that many seconds."""
import http.server, json, os, sys, time


class H(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("content-length", 0))).decode()
        with open(sys.argv[2], "a") as f:
            f.write(json.dumps({"t": time.time(), "body": body}) + "\n")
        if os.path.exists(sys.argv[2] + ".slow"):
            time.sleep(float(open(sys.argv[2] + ".slow").read()))
        self.send_response(200)
        self.send_header("content-length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


http.server.ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
