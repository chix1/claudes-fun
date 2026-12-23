"""Kör Saldo med påhittad data: python -m tests.demo, öppna sedan http://localhost:8612"""
import os
import random
import tempfile
import time

from saldo.collect import Collector
from saldo.config import load
from saldo.db import DB
from saldo.web import serve

from .fakes import GB, Fake

A = "Norra Blå Sista Den stilla Långa Röda Tysta Fjärde Vita Gömda Öde Salta".replace("Den stilla", "Stilla").split()
B = "Fyren Vintern Resan Skogen Kusten Hamnen Bron Natten Staden Ön Stormen Trädgården".split()


def main(days=60):
    rnd, fake, folder = random.Random(24), Fake(), tempfile.mkdtemp()
    names = [f"{a} {b}" for a in A for b in B]
    rnd.shuffle(names)
    movies, shows = names[:90], names[90:]
    now, ini = int(time.time()), os.path.join(folder, "disks.ini")
    start = now - days * 86400
    share = [.03, .24, .19, .22, .15, .17]   # hur det lediga utrymmet är fördelat på sex diskar

    def write_disks():
        with open(ini, "w") as f:
            for i, part in enumerate(share, 1):
                f.write(f'["disk{i}"]\nname="disk{i}"\ntype="Data"\nsize="17578328012"\nrotational="1"\n'
                        f'spundown="{int(i not in (2, 5))}"\ntemp="{31 + i if i in (2, 5) else "*"}"\n'
                        f'fsSize="17576897220"\nfsFree="{int(fake.free * part / 1024)}"\n')

    for i, m in enumerate(movies[:70]):
        fake.movie(i, m, rnd.uniform(15, 60), rnd.randint(1975, 2026))
    for i, s in enumerate(shows):
        for n in range(1, rnd.randint(2, 5)):
            fake.season(i, s, n, rnd.uniform(20, 90), 10)
    for i in range(1000, 3400):   # resten av biblioteket, så att mosaiken får rätt täthet
        fake.movie(i, f"{rnd.choice(A)} {rnd.choice(B)} {i - 998}", rnd.lognormvariate(2.1, .7), rnd.randint(1950, 2026))
    for i in range(1000, 1300):
        for n in range(1, int(rnd.lognormvariate(1, .6)) + 2):
            fake.season(i, f"{rnd.choice(A)} {rnd.choice(B)} {i - 998}", n, rnd.lognormvariate(3.2, .7), 10)
    for i in range(1000, 2400):
        t = start - int(rnd.triangular(1, 300, 90)) * 86400
        size = fake.movies[i]["sizeOnDisk"] / GB
        if rnd.random() < .2:
            fake.event("radarr", t, "out", i, size * rnd.uniform(.4, 4), source=str(i))
        fake.event("radarr", t + 1, "in", i, size, file_id=5000 + i)
    config = load({"RADARR_URL": fake.url + "/radarr", "RADARR_API_KEY": "nyckel", "SONARR_URL": fake.url + "/sonarr",
                   "SONARR_API_KEY": "nyckel", "QBITTORRENT_URL": fake.url + "/qbit", "QBITTORRENT_USERNAME": "a",
                   "QBITTORRENT_PASSWORD": "hemligt", "DB_PATH": folder + "/saldo.db", "DISKS_INI": ini,
                   "PORT": os.environ.get("PORT", "8612")})
    db = DB(config.db_path)
    collector, t, pending, new = Collector(config, db), start, [], 70
    fake.free = 6350 * GB
    while t <= now:
        if rnd.random() < .35:
            i = rnd.choice([x for x in fake.movies if x < 1000])
            m = fake.movies[i]
            old, size = m["sizeOnDisk"] / GB, rnd.uniform(6, 16)
            if old > 18:
                h = f"{t:x}"
                fake.event("radarr", t - 4000, "in", i, old, hash=h, file_id=t)
                fake.event("radarr", t - 60, "out", i, old)
                fake.event("radarr", t - 50, "in", i, size, file_id=t + 1)
                m["sizeOnDisk"] = int(size * GB)
                fake.torrents.append({"hash": h, "name": m["title"].replace(" ", ".") + ".2160p.WEB-DL", "size": int(old * GB),
                                      "completed": int(old * GB), "added_on": t})
                pending.append((t + 9 * 86400, old, h))
                fake.free -= size * GB
        if rnd.random() < .12:
            s = rnd.choice([x for x in fake.series.values() if x["id"] < 1000])
            st = rnd.choice(s["seasons"])["statistics"]
            if st["sizeOnDisk"] > 25 * GB:
                n = next(x["seasonNumber"] for x in s["seasons"] if x["statistics"] is st)
                for e in range(rnd.choice([10, 10, 6])):
                    item = s["id"] * 1000 + n * 100 + e
                    fake.event("sonarr", t - 60, "out", s["id"], 3, item=item, season=n)
                    fake.event("sonarr", t - 50, "in", s["id"], 1, item=item, season=n, file_id=t + item)
                size = st["sizeOnDisk"] * rnd.uniform(.3, .6)
                fake.free += st["sizeOnDisk"] - size
                st["sizeOnDisk"] = int(size)
            else:
                st["sizeOnDisk"] += 2 * GB
                st["episodeFileCount"] += 1
                fake.free -= 2 * GB
        if rnd.random() < .08 and new < 90:
            size = rnd.uniform(6, 16)
            fake.movie(new, movies[new], size, 2026)
            new += 1
            fake.free -= size * GB
        for p in [p for p in pending if p[0] <= t]:
            pending.remove(p)
            fake.free += p[1] * GB
            fake.torrents = [x for x in fake.torrents if x["hash"] != p[2]]
        write_disks()
        collector.sample_sleep()
        collector.poll(t)
        t += 6 * 3600
    for _ in range(12):
        collector.sample_sleep()
    collector.poll(now)
    print(f"http://localhost:{config.port}", flush=True)
    serve(config, db).serve_forever()


if __name__ == "__main__":
    main()
