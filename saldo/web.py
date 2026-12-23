"""Webbsidan och dess läs-API. Det finns inget anrop som ändrar något."""
import json
import logging
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .report import Report

STATIC = Path(__file__).parent / "static"
FILES = {"/": ("index.html", "text/html; charset=utf-8"), "/icon.svg": ("icon.svg", "image/svg+xml"),
         "/icon.png": ("icon.png", "image/png"), "/inter.woff2": ("inter.woff2", "font/woff2")}
CSP = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self'; font-src 'self'; connect-src 'self'"
log = logging.getLogger("saldo")


def serve(config, db):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            url = urlsplit(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            try:
                if url.path in FILES:
                    name, mime = FILES[url.path]
                    return self.reply(200, (STATIC / name).read_bytes(), mime)
                report = Report(config, db, time.time())
                if url.path == "/api/state":
                    return self.json(report.state(q.get("period", "week")))
                if url.path == "/api/posts":
                    offset = q.get("offset", "0")
                    return self.json(report.posts(q.get("period", "week"), q.get("kind", ""), q.get("sort", "time"),
                                                  int(offset) if offset.isdigit() else 0))
                if url.path == "/api/library":
                    return self.json(report.library(q.get("period", "week")))
                if url.path == "/api/seasons":
                    return self.json(report.seasons())
                if url.path == "/api/summary":
                    return self.json(report.summary())
                if url.path == "/healthz":
                    return self.json({"ok": True})
                self.reply(404, b"Finns inte", "text/plain; charset=utf-8")
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True
            except Exception:
                log.exception("Fel för %s", url.path)
                self.reply(500, b"Internt fel", "text/plain; charset=utf-8")

        def json(self, data):
            self.reply(200, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")

        def reply(self, code, body, mime):
            self.send_response(code)
            for k, v in (("Content-Type", mime), ("Content-Length", str(len(body))), ("Cache-Control", "no-cache"),
                         ("Content-Security-Policy", CSP), ("X-Content-Type-Options", "nosniff")):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("", config.port), Handler)
    server.daemon_threads = True
    return server
