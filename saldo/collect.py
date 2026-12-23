"""Bokföringen: läser av källorna och skriver poster."""
import logging
import time
from collections import defaultdict
from datetime import datetime

from .clients import ArrClient, QbitClient, SourceError, read_disks, season_title

log = logging.getLogger("saldo")
YEAR = 366 * 86400
MIN_CHANGE = 1_000_000       # mindre skillnader än 1 MB är brus
SUSPICIOUS_DROP = 0.75       # krymper biblioteket mer än så här på en gång väntar vi in fler avläsningar
CONFIRMATIONS = 3
# Filer som "försvann från disken" är oftast omskrivna av ett annat program (Muxarr t.ex.),
# så i den gamla historiken går det inte att veta om de faktiskt togs bort.
UNRELIABLE = ("MissingFromDisk", "NoLinkedEpisodes")


def classify(before, after, files_before, files_after):
    if after == 0:
        return "removed"
    if before == 0:
        return "new"
    if after > before:
        return "new" if files_after > files_before else "larger"
    return "removed" if files_after < files_before else "smaller"


class Collector:
    def __init__(self, config, db):
        self.c, self.db = config, db
        self.sleep = defaultdict(lambda: [0, 0])
        with db.tx() as con:
            # Egna mätningar känns igen på att totalen saknas. Inställningen gäller, även när den ändras.
            con.execute("DELETE FROM space WHERE total IS NULL")
            con.executemany("INSERT OR IGNORE INTO space VALUES (?,?,NULL)", config.known_points)

    # -- en hel avläsning ---------------------------------------------------
    def poll(self, now=None):
        now = int(now or time.time())
        status = {}
        clients = [ArrClient(a) for a in self.c.arrs]
        self.poll_space(clients, now)
        for client in clients:
            status[client.arr.name] = self._try(lambda: self.poll_app(client, now))
        if self.c.qbit_url:
            status["qBittorrent"] = self._try(self.poll_qbit)
        self.flush_sleep()
        self.db.put("status", status)
        self.db.put("polled", now)

    @staticmethod
    def _try(fn):
        try:
            return fn()
        except SourceError as e:
            log.warning("%s", e)
            return str(e)
        except Exception:
            log.exception("Oväntat fel")
            return "Något gick fel vid avläsningen. Detaljer finns i containerns logg."

    # -- Radarr/Sonarr ------------------------------------------------------
    def poll_app(self, client, now):
        app = client.arr.name
        state = self.db.get(f"app:{app}")
        # Historiken först: annars kan en film hinna importeras mellan läsningarna och se borttagen ut.
        events = client.events(state["events"] - 3600 if state else now - YEAR)
        lib = client.library()
        old = {r["key"]: r for r in self.db.all("SELECT * FROM snap WHERE app=?", app)}
        if state:
            was, is_now = sum(r["size"] for r in old.values()), sum(v[2] for v in lib.values())
            if is_now < was * SUSPICIOUS_DROP and state.get("held", 0) + 1 < CONFIRMATIONS:
                state["held"] = state.get("held", 0) + 1
                self.db.put(f"app:{app}", state)
                return (f"{app} visar plötsligt {round(100 - 100 * is_now / was)} % mindre på disk. "
                        "Inget bokförs förrän det har bekräftats av flera avläsningar.")
        posts = self.diff(app, old, lib, now) if state else self.backfill(client.arr, events, lib)
        with self.db.tx() as con:
            con.executemany(
                "INSERT OR IGNORE INTO events VALUES (:app,:id,:t,:dir,:reason,:hash,:parent,:item,:season,:file_id,:size,:source)",
                [{**e, "app": app} for e in events])
            con.executemany("INSERT INTO posts (t,app,title,kind,before,after,files,src) VALUES (?,?,?,?,?,?,?,?)", posts)
            con.execute("DELETE FROM snap WHERE app=?", (app,))
            con.executemany("INSERT INTO snap VALUES (?,?,?,?,?,?)", [(app, k, *v) for k, v in lib.items()])
            self.db.put(f"app:{app}", {"events": now, "since": state["since"] if state else now})
        log.info("%s: %d titlar, %d nya poster", app, len(lib), len(posts))
        return None

    @staticmethod
    def diff(app, old, lib, now):
        posts = []
        for key in old.keys() | lib.keys():
            o, n = old.get(key), lib.get(key)
            before, fb = (o["size"], o["files"]) if o else (0, 0)
            after, fa = (n[2], n[3]) if n else (0, 0)
            if abs(after - before) >= MIN_CHANGE:
                title = n[1] if n else o["title"]
                posts.append((now, app, title, classify(before, after, fb, fa), before, after, fa - fb, "live"))
        return posts

    def backfill(self, arr, events, lib):
        """Poster från tiden före Saldo, hopräknade per titel och dag ur appens historik."""
        titles = {k: v[1] for k, v in lib.items()}
        groups, seen = defaultdict(lambda: {"in": [0, 0], "out": [0, 0], "t": 0}), set()
        for e in sorted(events, key=lambda e: e["t"]):
            if e["reason"] in UNRELIABLE or not e["size"]:
                continue
            # En fil med flera avsnitt ger en rad per avsnitt men ligger bara en gång på disken.
            same = (e["dir"], e["file_id"]) if e["file_id"] else (e["dir"], e["parent"], e["source"], e["size"], int(e["t"] // 60))
            if same in seen:
                continue
            seen.add(same)
            key = f"m{e['parent']}" if arr.kind == "radarr" else f"s{e['parent']}:{e['season']}"
            title = titles.get(key)
            if not title and arr.kind == "sonarr" and e["season"] is not None:
                sibling = next((v[1] for v in lib.values() if v[0] == e["parent"]), None)
                title = season_title(sibling.rsplit(", ", 1)[0], e["season"]) if sibling else None
            if not title:
                continue
            day = datetime.fromtimestamp(e["t"], self.c.tz).date()
            g = groups[(day, title)]
            g[e["dir"]][0] += e["size"]
            g[e["dir"]][1] += 1
            g["t"] = int(e["t"])
        posts = []
        for (_, title), g in groups.items():
            (after, fa), (before, fb) = g["in"], g["out"]
            if abs(after - before) >= MIN_CHANGE:
                posts.append((g["t"], arr.name, title, classify(before, after, fb, fa), before, after, fa - fb, "history"))
        return posts

    # -- ledigt utrymme -----------------------------------------------------
    def poll_space(self, clients, now):
        """Unraids arraydiskar om de finns att läsa, annars volymen som Radarr eller Sonarr ser."""
        chosen, reading = self.db.get("space_source"), None
        disks = read_disks(self.c.disks_ini)
        if disks:
            reading = (sum(d["free"] for d in disks), sum(d["size"] for d in disks))
            if chosen and chosen["app"] != "unraid":
                # De gamla mätningarna gällde en annan volym och går inte att jämföra med.
                with self.db.tx() as con:
                    con.execute("DELETE FROM space WHERE total IS NOT NULL")
                log.info("Ledigt utrymme mäts nu på Unraids arraydiskar, utan cache")
            chosen = {"app": "unraid", "path": ""}
        elif not chosen or chosen["app"] != "unraid":
            # Håll fast vid samma källa. Två volymer omväxlande skulle se ut som stora hopp i saldot.
            if chosen and chosen["app"] not in [a.name for a in self.c.arrs]:
                chosen = None
            for client in clients:
                if chosen and chosen["app"] != client.arr.name:
                    continue
                try:
                    hit = client.space(self.c.space_path or (chosen or {}).get("path", ""))
                except SourceError:
                    hit = None
                if hit:
                    reading, chosen = hit[1:], {"app": client.arr.name, "path": hit[0]}
                    break
        if reading:
            with self.db.tx() as con:
                con.execute("INSERT OR REPLACE INTO space VALUES (?,?,?)", (now, *reading))
            self.db.put("space_source", chosen)

    # -- vad seedningen låser ----------------------------------------------
    def poll_qbit(self):
        torrents = QbitClient(self.c.qbit_url, self.c.qbit_user, self.c.qbit_password).torrents()
        held = []
        for t in torrents:
            hashes = {(t.get(k) or "").lower() for k in ("hash", "infohash_v1")} - {""}
            rows = [r for h in hashes for r in self.db.all("SELECT * FROM events WHERE hash=? AND dir='in'", h)]
            # Har samma torrent importerats om är det bara den senaste importen som räknas.
            latest = {(r["app"], r["item"]): r for r in sorted(rows, key=lambda r: r["t"])}
            files = {}
            for r in latest.values():
                # Ligger något av filens avsnitt kvar i biblioteket så delar de fortfarande utrymme.
                k = (r["app"], r["file_id"] or r["id"])
                files[k] = (r["size"], files.get(k, (0, True))[1] and self.is_replaced(r))
            dead = [size for size, gone in files.values() if gone]
            if dead:
                on_disk = t.get("completed") or t.get("size") or 0
                size = on_disk if len(dead) == len(files) else min(sum(dead), on_disk)
                if size:
                    held.append({"name": t.get("name", ""), "size": size, "added": t.get("added_on") or 0})
        held.sort(key=lambda h: -h["size"])
        self.db.put("held", {"total": sum(h["size"] for h in held), "count": len(held), "top": held[:5]})
        return None

    def is_replaced(self, e):
        if not self.db.one("SELECT 1 FROM snap WHERE app=? AND parent=? LIMIT 1", e["app"], e["parent"]):
            return True
        return bool(self.db.one(
            "SELECT 1 FROM events WHERE app=? AND item=? AND t>? AND (dir='out' OR file_id<>?) LIMIT 1",
            e["app"], e["item"], e["t"], e["file_id"]))

    # -- hur mycket diskarna sover ------------------------------------------
    def sample_sleep(self):
        day = datetime.now(self.c.tz).date().isoformat()
        for d in read_disks(self.c.disks_ini):
            if d["spins"]:
                s = self.sleep[(day, d["name"])]
                s[0] += d["asleep"]
                s[1] += 1

    def flush_sleep(self):
        """Skrivs bara en gång per avläsning, så att Saldo inte själv håller en disk vaken."""
        rows, self.sleep = self.sleep, defaultdict(lambda: [0, 0])
        with self.db.tx() as con:
            con.executemany(
                "INSERT INTO sleep VALUES (?,?,?,?) ON CONFLICT (day, disk) DO UPDATE SET "
                "asleep=asleep+excluded.asleep, samples=samples+excluded.samples",
                [(day, disk, a, n) for (day, disk), (a, n) in rows.items()])

    def run(self, stop):
        # Läs av direkt vid start så att ändrade inställningar syns, men inte i en omstartsloop.
        due = self.db.get("polled", 0) + 300
        while not stop.is_set():
            self.sample_sleep()
            if self.c.arrs or read_disks(self.c.disks_ini):
                if time.time() >= due:
                    self.poll()
                    due = time.time() + self.c.poll_minutes * 60
            stop.wait(300)
