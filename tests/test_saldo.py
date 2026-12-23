import json
import os
import tempfile
import threading
import unittest
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

from saldo.clients import read_disks
from saldo.collect import Collector, classify
from saldo.config import load
from saldo.db import DB
from saldo.report import Report
from saldo.web import serve

from .fakes import GB, Fake

TZ = ZoneInfo("Europe/Stockholm")
NOW = int(datetime(2026, 12, 23, 15, 0, tzinfo=TZ).timestamp())
HOUR, DAY = 3600, 86400

# Utdrag i samma format som /var/local/emhttp/disks.ini på en Unraid-server.
DISKS = '''["parity"]
name="parity"
size="17578328012"
rotational="1"
spundown="1"
temp="*"
type="Parity"
["disk1"]
idx="1"
name="disk1"
size="1000000000"
format="GPT: 4KiB-aligned"
rotational="1"
spundown="0"
temp="30"
type="Data"
fsSize="1000000000"
fsFree="100000000"
["disk2"]
name="disk2"
size="2000000000"
rotational="1"
spundown="1"
temp="*"
type="Data"
fsSize="2000000000"
fsFree="50000000"
["cache"]
name="cache"
rotational="0"
spundown="0"
temp="41"
type="Cache"
fsSize="900000000"
fsFree="400000000"
["disk3"]
name="disk3"
type="Data"
status="DISK_NP"
size="0"
["flash"]
name="flash"
type="Flash"
fsSize="30000000"
fsFree="29000000"
'''


class Case(unittest.TestCase):
    def setUp(self):
        self.fake = Fake()
        self.addCleanup(self.fake.close)
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.ini = os.path.join(self.dir.name, "disks.ini")
        self.start()

    def start(self, **env):
        self.config = load({
            "RADARR_URL": self.fake.url + "/radarr/", "RADARR_API_KEY": "nyckel",
            "SONARR_URL": self.fake.url + "/sonarr", "SONARR_API_KEY": "nyckel",
            "QBITTORRENT_URL": self.fake.url + "/qbit", "QBITTORRENT_USERNAME": "a", "QBITTORRENT_PASSWORD": "hemligt",
            "DB_PATH": os.path.join(self.dir.name, f"{len(os.listdir(self.dir.name))}.db"), "DISKS_INI": self.ini, **env})
        self.db = DB(self.config.db_path)
        self.addCleanup(self.db.con.close)
        self.collector = Collector(self.config, self.db)

    def poll(self, t):
        self.collector.poll(t)

    def report(self, t):
        return Report(self.config, self.db, t)

    def posts(self, t, **kw):
        return {p["title"]: p for p in self.report(t).posts("all", **kw)["items"]}


class Bookkeeping(Case):
    def test_first_reading_books_nothing_by_itself(self):
        self.fake.movie(1, "Dune", 20)
        self.poll(NOW)
        self.assertEqual(self.posts(NOW), {})

    def test_each_kind_of_change(self):
        f = self.fake
        f.movie(1, "Krymper", 40); f.movie(2, "Växer", 10); f.movie(3, "Bort", 15); f.movie(4, "Samma", 5)
        f.movie(9, "Barlast", 900); f.season(9, "Barlast", 1, 900, 9)   # så att bortfallsskyddet inte slår till
        f.season(1, "Serie", 1, 30, 10); f.season(1, "Serie", 2, 6, 2); f.season(1, "Serie", 0, 1, 1)
        self.poll(NOW)
        f.movie(1, "Krymper", 12); f.movie(2, "Växer", 14); del f.movies[3]; f.movie(5, "Ny", 8)
        f.season(1, "Serie", 1, 18, 10); f.season(1, "Serie", 2, 9, 3); f.season(1, "Serie", 0, 0, 0)
        self.poll(NOW + HOUR)
        got = {t: (p["kind"], round((p["before"] - p["after"]) / GB), p["files"]) for t, p in self.posts(NOW + HOUR).items()}
        self.assertEqual(got, {
            "Krymper (2020)": ("smaller", 28, 0), "Växer (2020)": ("larger", -4, 0),
            "Bort (2020)": ("removed", 15, -1), "Ny (2020)": ("new", -8, 1),
            "Serie, säsong 1": ("smaller", 12, 0), "Serie, säsong 2": ("new", -3, 1),
            "Serie, specialavsnitt": ("removed", 1, -1)})

    def test_classify_mixed_changes(self):
        self.assertEqual(classify(30, 20, 5, 6), "smaller")
        self.assertEqual(classify(30, 40, 6, 5), "larger")
        self.assertEqual(classify(30, 20, 6, 5), "removed")

    def test_statement_adds_up_to_the_byte(self):
        f = self.fake
        f.movie(1, "A", 40); f.movie(9, "Barlast", 900)
        self.poll(NOW - 8 * DAY)
        f.movie(1, "A", 10); f.movie(2, "B", 7); f.free += 3 * GB
        self.poll(NOW - DAY)
        s = self.report(NOW).state("week")["statement"]
        self.assertEqual(s["opening"] + sum(r["delta"] for r in s["rows"].values()) + s["other"], s["closing"])
        self.assertEqual(s["rows"]["smaller"], {"delta": 30 * GB, "count": 1})
        self.assertEqual(s["other"], 3 * GB - 30 * GB + 7 * GB)

    def test_statement_starts_where_measuring_started(self):
        f = self.fake
        f.movie(1, "A", 40); f.movie(9, "Barlast", 900)
        self.poll(NOW - DAY)
        f.movie(1, "A", 10); f.free += 30 * GB
        self.poll(NOW)
        s = self.report(NOW).state("year")["statement"]
        self.assertEqual((s["since"], s["opening"], s["rows"]["smaller"]["delta"], s["other"]), (NOW - DAY, 6000 * GB, 30 * GB, 0))

    def test_library_and_months(self):
        f = self.fake
        f.movie(1, "A", 40); f.movie(9, "Barlast", 900); f.season(1, "S, del", 1, 100, 5); f.season(1, "S, del", 2, 100, 5)
        self.poll(NOW - DAY)
        f.movie(1, "A", 10); f.movie(2, "B", 7); f.season(1, "S, del", 2, 60, 5)
        self.poll(NOW)
        lib = self.report(NOW).library("week")
        self.assertEqual(lib["movies"], [["Barlast (2020)", 900 * GB, 0, 0], ["A (2020)", 10 * GB, 30 * GB, 0], ["B (2020)", 7 * GB, -7 * GB, 1]])
        self.assertEqual(lib["series"], [["S, del", 160 * GB, 40 * GB, 0]])
        self.assertEqual(sum(x[1] for x in lib["movies"] + lib["series"]) + lib["free"] + lib["other"], 94000 * GB)
        months = self.report(NOW).months()
        self.assertEqual((months[0]["month"], len(months), months[-1]), ("2026-01", 12, {"month": "2026-12", "taken": 7 * GB, "freed": 70 * GB}))

    def test_sudden_drop_needs_confirmation(self):
        f = self.fake
        for i in range(10):
            f.movie(i, f"F{i}", 10)
        self.poll(NOW)
        f.movies.clear()
        self.poll(NOW + HOUR)
        self.assertIn("100 % mindre", self.db.get("status")["Radarr"])
        self.assertEqual(self.posts(NOW + HOUR), {})
        for i in range(10):
            f.movie(i, f"F{i}", 10)
        self.poll(NOW + 2 * HOUR)
        self.assertEqual(self.posts(NOW + 2 * HOUR), {})
        f.movies.clear()
        for n in (3, 4, 5):
            self.poll(NOW + n * HOUR)
        self.assertEqual(len(self.posts(NOW + 5 * HOUR)), 10)

    def test_outage_books_nothing_and_says_so(self):
        self.fake.movie(1, "A", 40)
        self.poll(NOW)
        self.fake.down = {"radarr"}
        self.poll(NOW + HOUR)
        self.assertEqual(self.db.get("status")["Radarr"], "Radarr svarade med fel 503.")
        self.assertIsNone(self.db.get("status")["Sonarr"])
        self.fake.down = set()
        self.poll(NOW + 2 * HOUR)
        self.assertEqual(self.posts(NOW + 2 * HOUR), {})
        self.assertEqual(self.report(NOW + 2 * HOUR).state("week")["problems"], [])

    def test_readable_errors(self):
        self.start(RADARR_API_KEY="fel", QBITTORRENT_PASSWORD="fel", SONARR_URL="http://127.0.0.1:1")
        self.poll(NOW)
        self.assertEqual(self.db.get("status"), {
            "Radarr": "Radarr godtar inte API-nyckeln.", "Sonarr": "Sonarr svarar inte på http://127.0.0.1:1.",
            "qBittorrent": "qBittorrent godtar inte inloggningen."})

    def test_never_changes_anything(self):
        self.poll(NOW)
        self.assertEqual({r for r in self.fake.requests if r[0] != "GET"}, {("POST", "/qbit/api/v2/auth/login")})


class Backfill(Case):
    def test_history_becomes_posts(self):
        f = self.fake
        f.movie(1, "Bytt", 12); f.movie(2, "Ny", 9); f.movie(3, "Omskriven", 9)
        f.season(7, "Serie", 2, 20, 10)
        t = NOW - 5 * DAY
        f.event("radarr", t, "out", 1, 40); f.event("radarr", t + 1, "in", 1, 12, file_id=11)
        f.event("radarr", t, "in", 2, 9, file_id=12)
        f.event("radarr", t, "out", 3, 9, reason="MissingFromDisk")
        # Dubbelavsnitt: två rader, en fil
        for ep in (1, 2):
            f.event("sonarr", t, "out", 7, 6, item=ep, season=2, source="gammal")
            f.event("sonarr", t + 1, "in", 7, 2, item=ep, season=2, file_id=50)
        f.event("sonarr", t, "in", 99, 5, item=9, file_id=60)   # serien finns inte kvar
        self.poll(NOW)
        got = {k: (p["kind"], round((p["before"] - p["after"]) / GB), p["src"]) for k, p in self.posts(NOW).items()}
        self.assertEqual(got, {"Bytt (2020)": ("smaller", 28, "history"), "Ny (2020)": ("new", -9, "history"),
                               "Serie, säsong 2": ("smaller", 4, "history")})

    def test_long_history_is_read_in_pages(self):
        for i in range(600):
            self.fake.movie(i, f"F{i}", 1)
            self.fake.event("radarr", NOW - i * 3600 - 60, "in", i, 1, file_id=i)
        self.fake.event("radarr", NOW - 500 * DAY, "in", 1, 1, file_id=9999)   # äldre än ett år
        self.poll(NOW)
        self.assertEqual(self.db.one("SELECT COUNT(*) n FROM events")["n"], 600)
        self.assertEqual(self.db.one("SELECT COUNT(*) n FROM posts WHERE kind='new'")["n"], 600)
        before = len(self.fake.requests)
        self.poll(NOW + HOUR)
        self.assertEqual(sum(p == "/radarr/api/v3/history" for _, p in self.fake.requests[before:]), 2)

    def test_no_double_booking_after_backfill(self):
        f = self.fake
        f.movie(1, "A", 9)
        f.event("radarr", NOW - DAY, "in", 1, 9, file_id=1)
        self.poll(NOW)
        f.movie(2, "B", 5)
        f.event("radarr", NOW + 60, "in", 2, 5, file_id=2)
        self.poll(NOW + HOUR)
        self.assertEqual(len(self.report(NOW + HOUR).posts("all")["items"]), 2)


class Seasons(Case):
    def test_series_with_seasons_left(self):
        self.start(KNOWN_POINTS="2026-12-21T12:00=6350")
        f, t = self.fake, int(datetime(2026, 12, 21, 9, 0, tzinfo=TZ).timestamp())
        def swap(series, season, episodes, when=t, replaced=True):
            for e in episodes:
                if replaced:
                    f.event("sonarr", when, "out", series, 3, item=series * 1000 + season * 100 + e, season=season)
                f.event("sonarr", when + 1, "in", series, 1, item=series * 1000 + season * 100 + e, season=season,
                        file_id=series * 1000 + season * 100 + e)
        for n in (0, 1, 2, 3, 4):
            f.season(1, "Halvvägs, kanske", n, 10 * n + 1, 10)
        swap(1, 1, range(10)); swap(1, 2, range(4))
        swap(1, 3, range(10), when=t - 30 * DAY)                    # byttes före mätningen
        f.season(2, "Klar", 1, 5, 2); swap(2, 1, range(2))
        f.season(3, "Orörd", 1, 5, 2); f.season(3, "Orörd", 2, 5, 2)
        f.season(4, "Bara nya avsnitt", 1, 5, 2); f.season(4, "Bara nya avsnitt", 2, 5, 2)
        swap(4, 2, range(2), replaced=False)
        self.poll(NOW)
        got = self.report(NOW).seasons()["series"]
        self.assertEqual([s["title"] for s in got], ["Halvvägs, kanske"])
        self.assertEqual([s["n"] for s in got[0]["done"]], [1])
        self.assertEqual([(s["n"], s["done"]) for s in got[0]["left"]], [(2, 4), (3, 0), (4, 0)])
        self.assertEqual(got[0]["size"], 93 * GB)


class Seeding(Case):
    def test_only_replaced_files_count(self):
        f, t = self.fake, NOW - 3 * DAY
        f.movie(1, "Bytt", 12); f.movie(2, "Kvar", 9); f.season(7, "Serie", 1, 20, 2)
        f.event("radarr", t, "in", 1, 40, hash="aa", file_id=1)
        f.event("radarr", t + 99, "out", 1, 40)
        f.event("radarr", t + 100, "in", 1, 12, hash="bb", file_id=2)
        f.event("radarr", t, "in", 2, 9, hash="cc", file_id=3)
        f.event("sonarr", t, "in", 7, 10, item=1, hash="dd", file_id=1)
        f.event("sonarr", t, "in", 7, 10, item=2, hash="dd", file_id=2)
        f.event("sonarr", t + 50, "in", 7, 3, item=2, hash="ee", file_id=3)
        f.torrents = [{"hash": h, "name": h, "size": s * GB, "completed": s * GB, "added_on": 1}
                      for h, s in (("aa", 41), ("bb", 12), ("cc", 9), ("dd", 20), ("ee", 3), ("okänd", 70))]
        self.poll(NOW)
        held = self.db.get("held")
        self.assertEqual([(h["name"], h["size"] // GB) for h in held["top"]], [("aa", 41), ("dd", 10)])
        self.assertEqual((held["total"], held["count"]), (51 * GB, 2))

    def test_removed_title_still_seeding(self):
        f = self.fake
        f.movie(1, "A", 10); f.movie(2, "B", 90)
        f.event("radarr", NOW - DAY, "in", 1, 10, hash="aa", file_id=1)
        f.torrents = [{"hash": "aa", "name": "A", "size": 10 * GB, "completed": 10 * GB}]
        self.poll(NOW)
        self.assertEqual(self.db.get("held")["total"], 0)
        del f.movies[1]; f.history["radarr"].clear()   # Radarr glömmer historiken, Saldo gör det inte
        self.poll(NOW + HOUR)
        self.assertEqual(self.db.get("held")["total"], 10 * GB)

    def test_same_torrent_imported_twice(self):
        f = self.fake
        f.movie(1, "A", 10)
        f.event("radarr", NOW - DAY, "in", 1, 10, hash="aa", file_id=1)
        f.event("radarr", NOW - DAY + 5, "in", 1, 10, hash="aa", file_id=2)
        f.torrents = [{"hash": "aa", "name": "A", "size": 10 * GB, "completed": 10 * GB}]
        self.poll(NOW)
        self.assertEqual(self.db.get("held")["total"], 0)


class Space(Case):
    def test_uses_the_library_volume(self):
        self.poll(NOW)
        s = self.report(NOW).state("week")
        self.assertEqual((s["free"], s["total"]), (6000 * GB, 94000 * GB))

    def test_known_points_and_trend(self):
        self.start(KNOWN_POINTS="2026-12-13T15:00=6200, 2026-12-18T15:00=6100,skräp")
        self.assertEqual(len(self.config.problems), 1)
        self.poll(NOW)
        s = self.report(NOW).state("month")
        self.assertEqual(s["trend"]["per_day"], -20 * GB)
        self.assertAlmostEqual((s["trend"]["full_at"] - NOW) / DAY, 300, delta=1)
        self.assertEqual(s["week"]["delta"], -200 * GB)

    def test_no_forecast_from_a_few_days(self):
        self.start(KNOWN_POINTS="2026-12-22T18:05=6769")
        self.poll(NOW)
        s = self.report(NOW).state("week")
        self.assertIsNone(s["trend"])
        self.assertFalse(s["week"]["full"])

    def test_unraid_disks(self):
        self.assertEqual(read_disks(self.ini), [])
        with open(self.ini, "w") as f:
            f.write(DISKS)
        disks = read_disks(self.ini)
        self.assertEqual([(d["name"], d["asleep"], d["temp"]) for d in disks], [("disk1", False, 30), ("disk2", True, None)])
        self.assertEqual(disks[0]["free"], 100000000 * 1024)
        for _ in range(12):
            self.collector.sample_sleep()
        self.poll(int(datetime.now().timestamp()))
        slept = {d["name"]: d["slept"] for d in self.report(datetime.now().timestamp()).disks()}
        self.assertEqual(slept, {"disk1": 0, "disk2": 1})

    def test_switches_to_the_array_and_stays_there(self):
        self.poll(NOW)
        self.assertEqual(self.report(NOW).state("week")["free"], 6000 * GB)
        with open(self.ini, "w") as f:
            f.write(DISKS)
        self.poll(NOW + HOUR)
        rows = self.db.all("SELECT free FROM space")
        self.assertEqual([r["free"] for r in rows], [150000000 * 1024])
        with open(self.ini, "w") as f:   # arrayen startar: disk2 är inte monterad än
            f.write(DISKS.replace('fsSize="2000000000"', 'fsSize=""'))
        self.poll(NOW + 2 * HOUR)
        os.remove(self.ini)
        self.poll(NOW + 3 * HOUR)
        self.assertEqual(len(self.db.all("SELECT free FROM space")), 1)

    def test_known_points_follow_the_setting(self):
        self.start(KNOWN_POINTS="2026-12-21T12:00=6350,2026-12-22T18:05=6769")
        self.poll(NOW)
        self.config.known_points = [(NOW - DAY, 5000 * GB)]
        Collector(self.config, self.db)
        self.assertEqual([r["free"] // GB for r in self.db.all("SELECT free FROM space ORDER BY t")], [5000, 6000])

    def test_unraid_only(self):
        with open(self.ini, "w") as f:
            f.write(DISKS)
        self.start(RADARR_URL="", RADARR_API_KEY="", SONARR_URL="", SONARR_API_KEY="", QBITTORRENT_URL="")
        self.poll(NOW)
        self.assertEqual(self.report(NOW).state("week")["free"], 150000000 * 1024)


class Web(Case):
    def test_endpoints(self):
        self.fake.movie(1, "A", 10)
        self.poll(int(datetime.now().timestamp()))
        self.config.port = 0
        server = serve(self.config, self.db)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"
        for path in ("/", "/icon.png", "/healthz", "/api/seasons", "/api/library", "/inter.woff2", "/api/state?period=year", "/api/posts?period=all&sort=size&offset=x"):
            with urllib.request.urlopen(base + path) as r:
                self.assertEqual(r.status, 200)
        with urllib.request.urlopen(base + "/api/summary") as r:
            body = r.read().decode()
        self.assertEqual(json.loads(body)["free_bytes"], 6000 * GB)
        self.assertNotIn("nyckel", body)
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(base + "/../config.py")


if __name__ == "__main__":
    unittest.main()
