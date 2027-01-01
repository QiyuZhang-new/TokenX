#!/usr/bin/env python3
"""Serve TokenX v0.5 static site under /TokenX/ subpath (matching GitHub Pages project URL)."""

from __future__ import annotations

import argparse
import http.server
import socketserver
from pathlib import Path


def make_handler(site_dir: Path, prefix: str = "/TokenX"):
    root = site_dir.resolve()
    norm_prefix = "/" + prefix.strip("/")

    class SubpathHandler(http.server.SimpleHTTPRequestHandler):
        def translate_path(self, path: str) -> str:
            clean = path.split("?", 1)[0].split("#", 1)[0]
            if clean == "/" or clean == norm_prefix:
                rel = "index.html"
            elif clean.startswith(norm_prefix + "/"):
                rel = clean[len(norm_prefix) + 1 :] or "index.html"
            else:
                # Explicitly return a nonexistent path outside prefix so wrong absolute paths fail with 404!
                return str(root / "__404_OUTSIDE_SUBPATH__")
            target = (root / rel).resolve()
            if not str(target).startswith(str(root)):
                return str(root / "__404_OUTSIDE_SUBPATH__")
            return str(target)

        def do_GET(self) -> None:
            clean = self.path.split("?", 1)[0].split("#", 1)[0]
            if clean == norm_prefix:
                self.send_response(302)
                self.send_header("Location", norm_prefix + "/")
                self.end_headers()
                return
            super().do_GET()

        def log_message(self, format: str, *args) -> None:
            pass

    return SubpathHandler


def main() -> int:
    parser = argparse.ArgumentParser(description="Serve TokenX v0.5 static site under /TokenX/ subpath.")
    parser.add_argument("--site-dir", type=Path, default=Path("site"))
    parser.add_argument("--host", type=str, default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--prefix", type=str, default="/TokenX")
    args = parser.parse_args()

    handler = make_handler(args.site_dir, args.prefix)
    socketserver.TCPServer.allow_reuse_address = True
    with socketserver.TCPServer((args.host, args.port), handler) as httpd:
        print(f"Serving {args.site_dir} at http://{args.host}:{args.port}{args.prefix}/ (Ctrl+C to stop)", flush=True)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
