"""Local web server for the test forms (never touches a real business)."""

from __future__ import annotations

import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

FIXTURES = Path(__file__).parent / "fixtures"
SUBMISSIONS: list[dict] = []


class Handler(SimpleHTTPRequestHandler):
    def log_message(self, *args):  # keep test output readable
        pass

    def do_GET(self):
        if self.path.startswith("/recaptcha/"):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<html><body><div>I'm not a robot</div></body></html>")
            return
        super().do_GET()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        SUBMISSIONS.append({k: v[0] for k, v in parse_qs(self.rfile.read(length).decode()).items()})
        self.send_response(303)
        self.send_header("Location", "/thank-you.html")
        self.end_headers()


def start(port: int = 0) -> tuple[ThreadingHTTPServer, int]:
    server = ThreadingHTTPServer(("127.0.0.1", port), partial(Handler, directory=str(FIXTURES)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]
