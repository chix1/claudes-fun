"""Låtsasversioner av Radarr, Sonarr och qBittorrent, med samma svarsformat som de riktiga."""
import json
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

GB = 10 ** 9


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Fake:
    def __init__(self):
        self.movies, self.series, self.torrents = {}, {}, []
        self.history = {"radarr": [], "sonarr": []}
        self.free, self.total = 6000 * GB, 94000 * GB
        self.key, self.password, self.down, self.requests = "nyckel", "hemligt", set(), []
        self.next_id = 1
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                fake.handle(self, "")

            def do_POST(self):
                fake.handle(self, self.rfile.read(int(self.headers["Content-Length"])).decode())

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    # -- innehåll
    def movie(self, id, title, gb, year=2020):
        self.movies[id] = {"id": id, "title": title, "year": year, "sizeOnDisk": int(gb * GB)}

    def season(self, id, title, n, gb, files):
        s = self.series.setdefault(id, {"id": id, "title": title, "seasons": []})
        s["seasons"] = [x for x in s["seasons"] if x["seasonNumber"] != n] + [
            {"seasonNumber": n, "statistics": {"sizeOnDisk": int(gb * GB), "episodeFileCount": files}}]

    def event(self, app, t, direction, parent, gb, item=None, season=1, hash="", file_id="", reason="Upgrade", source="x"):
        code = 3 if direction == "in" else {"radarr": 6, "sonarr": 5}[app]
        data = {"size": str(int(gb * GB))} | ({"fileId": str(file_id)} if direction == "in" else {"reason": reason})
        e = {"id": self.next_id, "date": iso(t), "_t": t, "_code": code, "sourceTitle": source, "data": data,
             "downloadId": hash.upper()}
        e |= {"movieId": parent} if app == "radarr" else {
            "seriesId": parent, "episodeId": item, "episode": {"seasonNumber": season}}
        self.next_id += 1
        self.history[app].append(e)

    # -- svar
    def handle(self, h, body):
        url = urlsplit(h.path)
        self.requests.append((h.command, url.path))
        parts = url.path.strip("/").split("/")
        app, path = parts[0], "/".join(parts[1:])
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        if app in self.down:
            return self.send(h, 503, b"")
        if app == "qbit":
            if path == "api/v2/auth/login":
                ok = parse_qs(body).get("password") == [self.password]
                return self.send(h, 200 if ok else 401, b"Ok.", {"Set-Cookie": "SID=abc; path=/"} if ok else {})
            if "SID=abc" not in (h.headers.get("Cookie") or ""):
                return self.send(h, 403, b"Forbidden")
            return self.send(h, 200, self.torrents)
        if h.headers.get("X-Api-Key") != self.key:
            return self.send(h, 401, b"")
        path = path.removeprefix("api/v3/")
        if path == "history":
            rows = sorted((e for e in self.history[app] if e["_code"] == int(q["eventType"])), key=lambda e: -e["_t"])
            size, page = int(q["pageSize"]), int(q["page"])
            return self.send(h, 200, {"page": page, "pageSize": size, "totalRecords": len(rows), "records": [
                {k: v for k, v in e.items() if k[0] != "_"} for e in rows[(page - 1) * size:page * size]]})
        self.send(h, 200, {
            "movie": list(self.movies.values()), "series": list(self.series.values()),
            "rootfolder": [{"path": "/data/media/x"}],
            "diskspace": [{"path": "/", "freeSpace": 1, "totalSpace": 999999 * GB},
                          {"path": "/config", "freeSpace": 2, "totalSpace": 500 * GB},
                          {"path": "/data", "freeSpace": int(self.free), "totalSpace": self.total}],
        }[path])

    def send(self, h, code, body, headers=None):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        h.send_response(code)
        for k, v in (headers or {}).items():
            h.send_header(k, v)
        h.send_header("Content-Length", str(len(raw)))
        h.end_headers()
        h.wfile.write(raw)
