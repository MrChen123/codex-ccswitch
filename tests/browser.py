"""Run python -B -m tests.browser and open the printed URL in a browser."""
from pathlib import Path
import tempfile

import app
from tests.fixtures import populate


class TestHandler(app.ViewerHandler):
    def do_POST(self):
        # Browser checks must never restart the real desktop.
        return self.respond(503, "样本服务禁止重启。".encode())

    def send_header(self, keyword, value):
        if keyword == "Content-Security-Policy":
            # Permit the test page to embed the synthetic viewer on the same origin.
            value = value.replace("frame-ancestors 'none'", "frame-ancestors 'self'")
        return super().send_header(keyword, value)

    def do_GET(self):
        if self.path == "/app.js":
            # Expose the module-local renderer only in the synthetic test page.
            source = (app.ROOT / "web" / "app.js").read_bytes()
            return self.respond(200, source + b"\nwindow.roundBar = roundBar;", "text/javascript")
        if self.path in ("/checks.html", "/checks.js"):
            mime = "text/html" if self.path.endswith("html") else "text/javascript"
            return self.respond(200, Path(__file__).with_name(self.path[1:]).read_bytes(), mime)
        return super().do_GET()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        with app.ThreadingHTTPServer((app.HOST, 17864), TestHandler) as server:
            server.db = Path(tmp) / "sample.db"
            populate(server.db)
            print("http://127.0.0.1:17864/checks.html", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
