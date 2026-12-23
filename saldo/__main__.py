import logging
import os
import signal
import threading

from .collect import Collector
from .config import load
from .db import DB
from .web import serve


def drop_root(folder):
    """Startar som root bara för att kunna ge /config rätt ägare, och lämnar sedan root."""
    if os.name != "posix" or os.getuid() != 0:
        return
    uid, gid = int(os.environ.get("PUID") or 99), int(os.environ.get("PGID") or 100)
    os.makedirs(folder, exist_ok=True)
    for path in [folder] + [os.path.join(folder, f) for f in os.listdir(folder) if f.startswith("saldo.db")]:
        os.chown(path, uid, gid)
    os.setgroups([])
    os.setgid(gid)
    os.setuid(uid)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    log = logging.getLogger("saldo")
    config = load()
    drop_root(os.path.dirname(os.path.abspath(config.db_path)))
    for p in config.problems:
        log.warning("%s", p)
    db = DB(config.db_path)
    collector, stop = Collector(config, db), threading.Event()
    worker = threading.Thread(target=collector.run, args=(stop,), daemon=True)
    worker.start()
    server = serve(config, db)
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown).start())
    log.info("Saldo lyssnar på port %d och läser av var %d:e minut", config.port, config.poll_minutes)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    stop.set()
    worker.join(5)
    collector.flush_sleep()


if __name__ == "__main__":
    main()
