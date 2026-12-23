"""Räknar fram det som visas."""
from datetime import datetime, timedelta
from statistics import median

from .clients import read_disks

DAY = 86400
PAGE = 60
KINDS = ("new", "smaller", "larger", "removed")
TREND_MIN_DAYS = 7
TREND_WINDOW = 30


class Report:
    def __init__(self, config, db, now):
        self.c, self.db, self.now = config, db, int(now)

    def period(self, name):
        local = datetime.fromtimestamp(self.now, self.c.tz)
        midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
        if name == "year":
            return int(midnight.replace(month=1, day=1).timestamp())
        if name == "all":
            return 0
        return int((midnight - timedelta(days=30 if name == "month" else 7)).timestamp())

    def _day(self, t):
        return datetime.fromtimestamp(t, self.c.tz).date().isoformat()

    def state(self, name):
        start = self.period(name)
        latest = self.db.one("SELECT * FROM space ORDER BY t DESC LIMIT 1")
        first = self.db.one("SELECT * FROM space ORDER BY t LIMIT 1")
        total = self.db.one("SELECT total FROM space WHERE total IS NOT NULL ORDER BY t DESC LIMIT 1")
        return {
            "now": self.now, "polled": self.db.get("polled"), "year": self._day(self.now)[:4],
            "configured": bool(self.c.arrs) or bool(read_disks(self.c.disks_ini)),
            "problems": self.c.problems + [s for s in self.db.get("status", {}).values() if s],
            "free": latest["free"] if latest else None, "total": total["total"] if total else None,
            "measured_since": first["t"] if first else None,
            "week": self.change(7 * DAY), "trend": self.trend(),
            "curve": self.curve(start), "statement": self.statement(start, latest),
            "months": self.months(), "held": self.db.get("held") if self.c.qbit_url else None,
            "disks": self.disks(),
        }

    def change(self, span):
        """Skillnaden mot för en vecka sedan, eller mot första mätningen om den är yngre."""
        latest = self.db.one("SELECT * FROM space ORDER BY t DESC LIMIT 1")
        if not latest:
            return None
        then = (self.db.one("SELECT * FROM space WHERE t<=? ORDER BY t DESC LIMIT 1", latest["t"] - span)
                or self.db.one("SELECT * FROM space ORDER BY t LIMIT 1"))
        if then["t"] == latest["t"]:
            return None
        return {"delta": latest["free"] - then["free"], "since": then["t"], "full": latest["t"] - then["t"] >= span}

    def daily(self, start):
        days = {}
        for r in self.db.all("SELECT t, free FROM space WHERE t>=? ORDER BY t", start):
            days[self._day(r["t"])] = (r["t"], r["free"])
        return list(days.values())

    def trend(self):
        """Typisk förändring per dag (medianen av alla parvisa lutningar, så att enstaka hopp inte styr)."""
        pts = self.daily(self.now - TREND_WINDOW * DAY)
        if len(pts) < 3 or pts[-1][0] - pts[0][0] < TREND_MIN_DAYS * DAY:
            return None
        slope = median((b[1] - a[1]) / (b[0] - a[0]) for i, a in enumerate(pts) for b in pts[i + 1:])
        out = {"per_day": round(slope * DAY), "full_at": None}
        if slope < 0:
            left = pts[-1][1] / -slope
            out["full_at"] = int(self.now + left) if left < 3 * 366 * DAY else None
        return out

    def curve(self, start):
        prior = self.db.one("SELECT t, free FROM space WHERE t<? ORDER BY t DESC LIMIT 1", start)
        rows = [(r["t"], r["free"]) for r in self.db.all("SELECT t, free FROM space WHERE t>=? ORDER BY t", start)]
        if len(rows) > 400:
            rows = self.daily(start)
        return ([(start, prior["free"])] if prior else []) + rows

    def statement(self, start, latest):
        sums = {k: {"delta": 0, "count": 0} for k in KINDS}
        # Ingående saldo är sista mätningen före periodens början. Började mätningen senare räknas det därifrån.
        opening = self.db.one("SELECT * FROM space WHERE t<=? ORDER BY t DESC LIMIT 1", start) \
            or self.db.one("SELECT * FROM space WHERE t<? ORDER BY t LIMIT 1", latest["t"] if latest else 0)
        since = opening["t"] if opening else start
        for r in self.db.all(
                "SELECT kind, SUM(before-after) d, COUNT(*) n FROM posts WHERE t>? AND t<=? GROUP BY kind",
                since, latest["t"] if latest and opening else self.now):
            sums[r["kind"]] = {"delta": r["d"], "count": r["n"]}
        out = {"rows": sums, "since": max(since, start), "opening": None, "closing": latest["free"] if latest else None, "other": None}
        if opening:
            out["opening"] = opening["free"]
            out["other"] = latest["free"] - opening["free"] - sum(s["delta"] for s in sums.values())
        return out

    def months(self):
        """Vad som tog plats och vad som frigjordes, månad för månad det senaste året."""
        y, m = map(int, self._day(self.now)[:7].split("-"))
        keys = [f"{y - (m - 1 - i < 0)}-{(m - 1 - i) % 12 + 1:02}" for i in range(11, -1, -1)]
        out = {k: {"month": k, "taken": 0, "freed": 0} for k in keys}
        for r in self.db.all("SELECT t, before-after d FROM posts WHERE t>=?", self.now - 370 * DAY):
            month = out.get(self._day(r["t"])[:7])
            if month:
                month["freed" if r["d"] > 0 else "taken"] += abs(r["d"])
        return list(out.values())

    def library(self, name):
        """Allt som ligger på arrayen, störst först: [titel, byte, förändring under perioden, 1 om ny]."""
        changed = {(r["app"], r["title"]): (r["d"], r["new"]) for r in self.db.all(
            "SELECT app, title, SUM(before-after) d, MAX(kind='new' AND before=0) new FROM posts WHERE t>=? GROUP BY app, title",
            self.period(name))}
        movies, series = [], {}
        for r in self.db.all("SELECT * FROM snap"):
            delta, new = changed.get((r["app"], r["title"]), (0, 0))
            if r["key"][0] == "m":
                movies.append([r["title"], r["size"], delta, new])
            else:
                s = series.setdefault((r["app"], r["parent"]), [r["title"].rsplit(", ", 1)[0], 0, 0, 1])
                s[1] += r["size"]
                s[2] += delta
                s[3] &= new
        big = lambda rows: sorted(rows, key=lambda x: -x[1])
        latest = self.db.one("SELECT * FROM space WHERE total IS NOT NULL ORDER BY t DESC LIMIT 1")
        out = {"movies": big(movies), "series": big(series.values()), "free": 0, "other": 0}
        if latest:
            out["free"] = latest["free"]
            out["other"] = max(0, latest["total"] - latest["free"] - sum(x[1] for x in out["movies"] + out["series"]))
        return out

    def posts(self, name, kind="", sort="time", offset=0):
        start = self.period(name)
        where, args = "t>=?", [start]
        if kind in KINDS:
            where, args = where + " AND kind=?", args + [kind]
        order = "ABS(before-after) DESC, id" if sort == "size" else "day DESC, ABS(before-after) DESC, id"
        # Dagen räknas i Python-tidszonen, inte i UTC.
        with self.db.lock:
            self.db.con.create_function("localday", 1, self._day, deterministic=False)
            rows = self.db.all(
                f"SELECT *, localday(t) day FROM posts WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?",
                *args, PAGE + 1, max(0, offset))
        items = [{"t": r["t"], "day": r["day"], "app": r["app"], "title": r["title"], "kind": r["kind"],
                  "before": r["before"], "after": r["after"], "files": r["files"], "src": r["src"]} for r in rows[:PAGE]]
        balance = {self._day(t): free for t, free in self.daily(start)} if items else {}
        return {"items": items, "more": len(rows) > PAGE, "balance": balance}

    def disks(self):
        since = self._day(self.now - 7 * DAY)
        sleep = {r["disk"]: r["a"] / r["n"] for r in self.db.all(
            "SELECT disk, SUM(asleep) a, SUM(samples) n FROM sleep WHERE day>=? GROUP BY disk HAVING n>=12", since)}
        return [{**d, "slept": sleep.get(d["name"])} for d in read_disks(self.c.disks_ini)]

    def seasons(self):
        """Serier där minst en säsong har bytts ut sedan mätningen började, men inte alla."""
        first = self.db.one("SELECT t FROM space ORDER BY t LIMIT 1")
        if not first:
            return {"since": None, "series": []}
        since = int(datetime.fromtimestamp(first["t"], self.c.tz).replace(hour=0, minute=0, second=0).timestamp())
        fresh, swapped = {}, set()
        for r in self.db.all("SELECT app, parent, season, item, dir, reason FROM events WHERE t>=? AND season>0", since):
            key = (r["app"], r["parent"], r["season"])
            if r["dir"] == "in":
                fresh.setdefault(key, set()).add(r["item"])
            elif r["reason"] == "Upgrade":
                swapped.add(key)
        series = {}
        for r in self.db.all("SELECT * FROM snap WHERE key LIKE 's%:%'"):
            n = int(r["key"].split(":")[1])
            if n == 0:
                continue   # specialavsnitt byts sällan ut som säsong
            key = (r["app"], r["parent"], n)
            s = series.setdefault(key[:2], {"title": r["title"].rsplit(", ", 1)[0], "done": [], "left": [], "swapped": False})
            done = min(len(fresh.get(key, ())), r["files"])
            s["swapped"] |= key in swapped and done > 0
            s["done" if done >= r["files"] else "left"].append({"n": n, "size": r["size"], "files": r["files"], "done": done})
        out = []
        for s in series.values():
            if s.pop("swapped") and s["left"]:
                for part in ("done", "left"):
                    s[part].sort(key=lambda x: x["n"])
                s["size"] = sum(x["size"] for x in s["left"])
                out.append(s)
        out.sort(key=lambda s: (-s["size"], s["title"]))
        return {"since": since, "series": out}

    def summary(self):
        """Platt och litet, för widgetar och Homepage."""
        latest = self.db.one("SELECT * FROM space ORDER BY t DESC LIMIT 1")
        total = self.db.one("SELECT total FROM space WHERE total IS NOT NULL ORDER BY t DESC LIMIT 1")
        week, trend, held = self.change(7 * DAY), self.trend(), self.db.get("held")
        problems = [s for s in self.db.get("status", {}).values() if s]
        return {
            "free_bytes": latest["free"] if latest else None,
            "total_bytes": total["total"] if total else None,
            "used_percent": round(100 - 100 * latest["free"] / total["total"], 1) if latest and total else None,
            "week_change_bytes": week["delta"] if week else None,
            "per_day_bytes": trend["per_day"] if trend else None,
            "full_at": self._day(trend["full_at"]) if trend and trend["full_at"] else None,
            "held_by_seeding_bytes": held["total"] if held else None,
            "problem": problems[0] if problems else None,
        }
