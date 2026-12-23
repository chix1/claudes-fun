"""Inställningar, enbart från miljövariabler."""
import os
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class Arr:
    name: str      # visas för användaren, t.ex. "Radarr" eller "Sonarr 2"
    kind: str      # "radarr" | "sonarr"
    url: str
    key: str


@dataclass
class Config:
    arrs: list = field(default_factory=list)
    qbit_url: str = ""
    qbit_user: str = ""
    qbit_password: str = ""
    db_path: str = "/config/saldo.db"
    disks_ini: str = "/unraid/disks.ini"
    space_path: str = ""
    poll_minutes: int = 60
    known_points: list = field(default_factory=list)
    problems: list = field(default_factory=list)
    port: int = 8612
    tz: ZoneInfo = ZoneInfo("Europe/Stockholm")


def load(env=os.environ) -> Config:
    c = Config()
    get = lambda k, d="": (env.get(k) or d).strip()
    c.tz = ZoneInfo(get("TZ", "Europe/Stockholm"))
    for kind in ("radarr", "sonarr"):
        for n in range(1, 10):
            prefix = kind.upper() + ("" if n == 1 else f"_{n}")
            url, key = get(f"{prefix}_URL").rstrip("/"), get(f"{prefix}_API_KEY")
            if url and key:
                name = kind.capitalize() + ("" if n == 1 else f" {n}")
                c.arrs.append(Arr(name, kind, url, key))
            elif url or key:
                c.problems.append(f"{prefix}_URL och {prefix}_API_KEY måste båda vara ifyllda.")
    c.qbit_url = get("QBITTORRENT_URL").rstrip("/")
    c.qbit_user = get("QBITTORRENT_USERNAME")
    c.qbit_password = env.get("QBITTORRENT_PASSWORD") or ""
    c.db_path = get("DB_PATH", c.db_path)
    c.disks_ini = get("DISKS_INI", c.disks_ini)
    c.space_path = get("SPACE_PATH")
    c.port = int(get("PORT", str(c.port)))
    c.poll_minutes = max(5, int(get("POLL_MINUTES", "60")))
    c.known_points = _points(get("KNOWN_POINTS"), c)
    return c


def _points(text, c):
    """"2026-12-22T18:05=6769, ..." -> [(epoch, bytes)]. Värdet är ledigt utrymme i GB."""
    out = []
    for part in filter(None, (p.strip() for p in text.split(","))):
        try:
            when, gb = part.split("=")
            t = datetime.fromisoformat(when.strip())
            if t.tzinfo is None:
                t = t.replace(tzinfo=c.tz)
            out.append((int(t.timestamp()), int(float(gb) * 1e9)))
        except ValueError:
            c.problems.append(f"KNOWN_POINTS: kunde inte läsa \"{part}\". Skriv t.ex. 2026-12-22T18:05=6769.")
    return out
