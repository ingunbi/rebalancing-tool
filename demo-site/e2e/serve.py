"""Serve the generated Pages site on loopback for the Chromium tests."""

from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class PreviewServer(ThreadingHTTPServer):
    request_queue_size = 64


class PreviewHandler(SimpleHTTPRequestHandler):
    protocol_version = "HTTP/1.1"


if __name__ == "__main__":
    site = Path(__file__).resolve().parents[2] / "dist" / "pages"
    if not (site / "demo.html").is_file():
        raise SystemExit("Run python3 demo-site/build.py --site dist/pages first.")
    handler = partial(PreviewHandler, directory=str(site))
    with PreviewServer(("127.0.0.1", 4173), handler) as server:
        server.serve_forever()
