import argparse
import os
import re
import secrets
import threading
from pathlib import Path

import httpx
from waitress import serve

from .dav import Agenda
from .feeds import Feed
from .worker import Worker


def main():
    parser = argparse.ArgumentParser(description="Personal CalDAV server")
    parser.add_argument("--demo", action="store_true", help="Use separate sample data and no feeds")
    args = parser.parse_args()
    root = Path(os.getenv("AGENDA_DATA_DIR", ".data"))
    password = os.getenv("AGENDA_PASSWORD")
    feeds = {}
    if args.demo:
        directory = root / "demo"
        if not password:
            directory.mkdir(parents=True, mode=0o700, exist_ok=True)
            path = directory / "password"
            if not path.exists():
                with os.fdopen(
                    os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
                ) as f:
                    f.write(secrets.token_urlsafe(24) + "\n")
            password = path.read_text().strip()
    else:
        directory = root / "live"
        if not password:
            parser.error("Set AGENDA_PASSWORD or use --demo")
        for key, url in os.environ.items():
            if url and re.fullmatch(r"AGENDA_ICS_[A-Z0-9_]+", key):
                feeds[key.removeprefix("AGENDA_ICS_").lower()] = Feed(url)

    app = Agenda(directory / "calendars", password, demo=args.demo)
    with httpx.Client(timeout=10, headers={"User-Agent": "Agenda/0.1"}) as client:
        worker = Worker(app, client, feeds)
        threading.Thread(target=worker.run, name="agenda", daemon=True).start()
        # Radicale checks the public port when a client moves an event between calendars.
        serve(
            app,
            host=os.getenv("AGENDA_HOST", "127.0.0.1"),
            port=int(os.getenv("PORT", "5232")),
            trusted_proxy="127.0.0.1",
            trusted_proxy_headers={"x-forwarded-proto"},
        )


if __name__ == "__main__":
    main()
