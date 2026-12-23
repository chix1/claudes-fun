"""Läser från Radarr, Sonarr, qBittorrent och Unraid. Ingenting här ändrar något."""
import configparser
import http.cookiejar
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

OUT_EVENT = {"radarr": 6, "sonarr": 5}   # MovieFileDeleted / EpisodeFileDeleted
IN_EVENT = 3                             # DownloadFolderImported
HISTORY_PAGE = 250


class SourceError(Exception):
    """Fel med en text som går att visa som den är."""


def _open(opener, req, name, url, timeout):
    try:
        with opener.open(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            what = "inloggningen" if name == "qBittorrent" else "API-nyckeln"
            raise SourceError(f"{name} godtar inte {what}.") from None
        raise SourceError(f"{name} svarade med fel {e.code}.") from None
    except (urllib.error.URLError, OSError, ValueError):
        raise SourceError(f"{name} svarar inte på {url}.") from None


def _json(raw, name, url):
    try:
        return json.loads(raw)
    except ValueError:
        raise SourceError(f"{name} gav inget begripligt svar. Kontrollera adressen {url}.") from None


class ArrClient:
    def __init__(self, arr):
        self.arr = arr
        self.opener = urllib.request.build_opener()

    def get(self, path, timeout=180, **params):
        url = f"{self.arr.url}/api/v3/{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={"X-Api-Key": self.arr.key, "Accept": "application/json"})
        return _json(_open(self.opener, req, self.arr.name, self.arr.url, timeout), self.arr.name, self.arr.url)

    def library(self):
        """{nyckel: (förälder, titel, byte, antal filer)} för allt som har filer."""
        out = {}
        if self.arr.kind == "radarr":
            for m in self.get("movie"):
                size = m.get("sizeOnDisk") or (m.get("movieFile") or {}).get("size") or 0
                if size > 0:
                    year = f" ({m['year']})" if m.get("year") else ""
                    out[f"m{m['id']}"] = (m["id"], m["title"] + year, size, 1)
        else:
            for s in self.get("series"):
                for season in s.get("seasons") or []:
                    st = season.get("statistics") or {}
                    if (st.get("sizeOnDisk") or 0) > 0:
                        n = season["seasonNumber"]
                        out[f"s{s['id']}:{n}"] = (
                            s["id"], season_title(s["title"], n), st["sizeOnDisk"], st.get("episodeFileCount") or 0)
        return out

    def events(self, since):
        """Importerade och borttagna filer sedan en tidpunkt, ur appens egen historik."""
        out = {}
        for code, direction in ((IN_EVENT, "in"), (OUT_EVENT[self.arr.kind], "out")):
            for h in self._history(code, since):
                data = {k.lower(): v for k, v in (h.get("data") or {}).items()}
                movie = self.arr.kind == "radarr"
                out[h["id"]] = {
                    "id": h["id"], "t": _ts(h["date"]), "dir": direction, "reason": data.get("reason") or "",
                    "hash": (h.get("downloadId") or "").lower(),
                    "parent": h.get("movieId") if movie else h.get("seriesId"),
                    "item": h.get("movieId") if movie else h.get("episodeId"),
                    "season": None if movie else (h.get("episode") or {}).get("seasonNumber"),
                    "file_id": data.get("fileid") or "", "size": _int(data.get("size")),
                    "source": h.get("sourceTitle") or "",
                }
        return list(out.values())

    def _history(self, code, since):
        """Nyast först, en sida i taget. Allt på en gång blir för tungt för en Sonarr med lång historik."""
        extra = {"includeEpisode": "true"} if self.arr.kind == "sonarr" else {}
        page = 1
        while True:
            rows = self.get("history", page=page, pageSize=HISTORY_PAGE, sortKey="date", sortDirection="descending",
                            eventType=code, **extra).get("records") or []
            for h in rows:
                if _ts(h["date"]) < since:
                    return
                yield h
            if len(rows) < HISTORY_PAGE:
                return
            page += 1

    def space(self, want=""):
        """(sökväg, ledigt, totalt) för den volym som biblioteket ligger på."""
        disks = [d for d in self.get("diskspace") if d.get("totalSpace")]
        roots = [r["path"] for r in self.get("rootfolder") if r.get("path")]
        found = []
        for root in [want] if want else roots:
            hits = [d for d in disks if _inside(root, d["path"])]
            if hits:
                best = max(hits, key=lambda d: len(d["path"]))
                # "/" är containerns egen disk, inte biblioteket
                if best["path"] != "/" or want == "/":
                    found.append((best["path"], best["freeSpace"], best["totalSpace"]))
        return max(found, key=lambda f: f[2]) if found else None


class QbitClient:
    def __init__(self, url, user, password):
        self.url, self.user, self.password = url, user, password

    def torrents(self):
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        headers = {"Referer": self.url, "Origin": self.url}
        if self.user:
            body = urllib.parse.urlencode({"username": self.user, "password": self.password}).encode()
            req = urllib.request.Request(f"{self.url}/api/v2/auth/login", data=body, headers=headers)
            _open(opener, req, "qBittorrent", self.url, 30)
        req = urllib.request.Request(f"{self.url}/api/v2/torrents/info", headers=headers)
        return _json(_open(opener, req, "qBittorrent", self.url, 60), "qBittorrent", self.url)


def read_disks(path):
    """Arrayens datadiskar ur Unraids statusfil. Den ligger i minnet, så läsningen väcker inga diskar.

    Cache, andra pooler, paritet och USB-stickan räknas inte. Är någon disk inte monterad (arrayen
    startar eller är stoppad) blir svaret tomt, annars skulle summan se ut som ett ras.
    """
    ini = configparser.ConfigParser(interpolation=None, strict=False, delimiters=("=",))
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            ini.read_file(f)
    except (OSError, configparser.Error):
        return []
    out = []
    for section in ini.sections():
        d = {k: v.strip('"') for k, v in ini[section].items()}
        if d.get("type") != "Data" or not _int(d.get("size")):
            continue
        size = _int(d.get("fssize")) * 1024
        if not size:
            return []
        temp = d.get("temp", "")
        out.append({
            "name": d.get("name") or section.strip('"'),
            "size": size, "free": _int(d.get("fsfree")) * 1024,
            "spins": d.get("rotational") != "0", "asleep": d.get("spundown") == "1",
            "temp": int(temp) if temp.isdigit() else None,
        })
    return out


def season_title(title, n):
    return f"{title}, specialavsnitt" if n == 0 else f"{title}, säsong {n}"


def _inside(path, mount):
    return mount == "/" or (path.rstrip("/") + "/").startswith(mount.rstrip("/") + "/")


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _ts(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
