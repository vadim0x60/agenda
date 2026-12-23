import hashlib
import re
import secrets
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import radicale
from icalendar import Calendar, Event
from radicale import auth, config, item, rights, storage

USER = "agenda"
# MetaCalendar and the first Agenda data directories used these spellings.
LEGACY_NAMES = {"uncommited": "uncommitted", "commited": "committed"}
DERIVED = ("sun", "weather")

# Color, UTC hour and sample title. Samples have no location, so they never make API calls.
CALENDARS = {
    "uncommitted": ("#AF52DEFF", 9, "Museum visit?"),
    "committed": ("#007AFFFF", 10, "Team meeting"),
    "crucial": ("#FF3B30FF", 11, "Passport appointment"),
    "log": ("#34C759FF", 12, "Park walk"),
    "stays": ("#A2845EFF", 16, "Hotel check-in"),
    "sun": ("#FF9500FF", 8, "Sunrise"),
    "weather": ("#32ADE6FF", 14, "Rain showers"),
}
PLANNING = tuple(name for name in CALENDARS if name not in DERIVED)


class Auth(auth.BaseAuth):
    def _login(self, login, password):
        expected = self.configuration.get("auth", "password")
        if login == USER and secrets.compare_digest(password.encode(), expected.encode()):
            return USER
        return ""


class Rights(rights.BaseRights):
    def authorization(self, user, user_groups, path):
        if user != USER:
            return ""
        path = path.strip("/")
        if path in ("", USER):
            return "R"
        owner, _, name = path.partition("/")
        if owner != USER or name not in CALENDARS:
            return ""
        return "r" if name in DERIVED else "rw"


def resource(name: str, *components) -> item.Item:
    """Validate a whole CalDAV resource (one UID, including any recurrence overrides)."""
    calendar = Calendar()
    calendar.add("version", "2.0")
    calendar.add("prodid", "-//Agenda//CalDAV//EN")
    for component in components:
        calendar.add_component(component)
    entry = item.Item(collection_path=f"{USER}/{name}", text=calendar.to_ical().decode())
    item.check_and_sanitize_items([entry.vobject_item], 10000, tag="VCALENDAR")
    entry.prepare()
    return entry


def sample(name: str, now: datetime) -> item.Item:
    _, hour, title = CALENDARS[name]
    start = (now + timedelta(days=1)).replace(hour=hour, minute=0, second=0, microsecond=0)
    event = Event.new(
        uid=f"sample-{name}@agenda",
        summary=f"Test: {title}",
        start=start,
        end=start + timedelta(minutes=30),
        stamp=now,
        transparency="TRANSPARENT",
    )
    return resource(name, event)


def filename(source: str, uid: str) -> str:
    return f"agenda-{source}-{hashlib.sha256(uid.encode()).hexdigest()}.ics"


def content(entry: item.Item) -> str:
    # Rebuilding a snapshot must not bump the sync token just because time passed.
    return re.sub(r"(?m)^DTSTAMP:.*$", "", entry.serialize())


class Agenda:
    def __init__(self, directory: Path, password: str, *, demo: bool = False):
        if not password:
            raise ValueError("Set AGENDA_PASSWORD to a nonempty password")
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        settings = config.load([])
        settings.update(
            {
                "auth": {"type": __name__, "password": password},
                "rights": {
                    "type": __name__,
                    "permit_delete_collection": False,
                    "permit_overwrite_collection": False,
                },
                "storage": {"filesystem_folder": str(directory.absolute())},
                "web": {"type": "none"},
            }
        )
        self.store = storage.load(settings)
        self.changed = threading.Event()
        self._provision(demo)
        # Share one storage instance and its locks with the HTTP request threads.
        settings = settings.copy()
        settings.update({"storage": {"type": lambda _: self.store}})
        self.dav = radicale.Application(settings)

    def _provision(self, demo: bool):
        now = datetime.now(UTC)
        with self.store.acquire_lock("w"):
            if not next(iter(self.store.discover(f"/{USER}/")), None):
                self.store.create_collection(f"/{USER}/")
            for old, new in LEGACY_NAMES.items():
                calendar = next(iter(self.store.discover(f"/{USER}/{old}/")), None)
                if calendar is None:
                    continue
                path = f"/{USER}/{new}/"
                if next(iter(self.store.discover(path)), None):
                    raise RuntimeError(f"Cannot rename {old}: {new} already exists")
                props = calendar.get_meta()
                if props.get("D:displayname") == old:
                    calendar.set_meta({**props, "D:displayname": new})
                self.store.move_collection(calendar, path)

            for name, (color, _, _) in CALENDARS.items():
                path = f"/{USER}/{name}/"
                if next(iter(self.store.discover(path)), None):
                    continue  # Creating with properties would replace an existing calendar.
                collection, _, _ = self.store.create_collection(
                    path,
                    props={
                        "tag": "VCALENDAR",
                        "D:displayname": f"#{name}" if name in DERIVED else name,
                        "ICAL:calendar-color": color,
                        "C:supported-calendar-component-set": "VEVENT",
                    },
                )
                if demo:
                    collection.upload("sample.ics", sample(name, now))

    def __call__(self, environ, start_response):
        # Radicale's item hooks omit MOVE. Observe successful writes at the WSGI boundary
        # so moving an event into or out of stays also updates both derived calendars.
        def respond(status, headers, exc_info=None):
            if status.startswith("2") and environ["REQUEST_METHOD"] in {"PUT", "DELETE", "MOVE"}:
                self.changed.set()
            return start_response(status, headers, exc_info)

        return self.dav(environ, respond)

    def _collection(self, name: str) -> storage.BaseCollection:
        return next(iter(self.store.discover(f"/{USER}/{name}/")))

    def inputs(self, start: datetime, end: datetime) -> list[tuple[str, str]]:
        with self.store.acquire_lock("r"):
            return [
                (name, entry.serialize())
                for name in PLANNING
                for entry in self._collection(name).get_all()
                if entry.time_range[0] < end.timestamp() and entry.time_range[1] > start.timestamp()
            ]

    def reconcile(self, name: str, snapshots: dict[str, list[item.Item]]):
        """Only touch files owned by sources with a complete, validated snapshot."""
        with self.store.acquire_lock("w"):
            collection = self._collection(name)
            current = {entry.href: entry for entry in collection.get_all()}
            owned = {
                href
                for href, entry in current.items()
                if any(href == filename(source, entry.uid) for source in snapshots)
            }
            # A manual event wins over a feed copy. Two feeds may carry the same invitation.
            seen = {entry.uid for href, entry in current.items() if href not in owned}
            for source, entries in snapshots.items():
                for entry in entries:
                    href = filename(source, entry.uid)
                    if entry.uid in seen or (href in current and href not in owned):
                        continue
                    seen.add(entry.uid)
                    owned.discard(href)
                    if href not in current or content(current[href]) != content(entry):
                        collection.upload(href, entry)
            for href in owned:
                collection.delete(href)
