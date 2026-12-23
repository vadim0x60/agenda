import logging
from collections import defaultdict
from datetime import UTC, datetime

import httpx
from icalendar import Calendar, Event
from radicale.item import Item

from .dav import Agenda, resource

logger = logging.getLogger(__name__)


def parse_feed(data: bytes) -> list[Item]:
    calendar = Calendar.from_ical(data)
    if (
        calendar.name != "VCALENDAR"
        or calendar.get("VERSION") != "2.0"
        or any(c.errors for c in calendar.walk())
    ):
        raise ValueError("Invalid calendar")

    series = defaultdict(list)
    for event in calendar.events:
        if not event.get("UID"):
            raise ValueError("Missing event UID")
        series[str(event["UID"])].append(event)

    result = []
    for events in series.values():
        masters = [e for e in events if "RECURRENCE-ID" not in e]
        if len(masters) > 1:
            raise ValueError("Duplicate event UID")
        if masters and masters[0].get("STATUS") == "CANCELLED":
            continue
        active: list[Event] = []
        for event in events:
            if event.get("STATUS") == "CANCELLED":
                if masters:
                    masters[0].add("exdate", event["RECURRENCE-ID"].dt)
                continue
            if "DTSTART" not in event or event.end < event.start:
                raise ValueError("Invalid event time")
            # Invitations stay with the original provider. These are personal copies.
            event.pop("ATTENDEE", None)
            event.pop("ORGANIZER", None)
            if "DTSTAMP" not in event:
                event.add("dtstamp", datetime.now(UTC))
            active.append(event)
        if active:
            result.append(resource("committed", *calendar.timezones, *active))
    return result


class Feed:
    def __init__(self, url: str):
        self.url = httpx.URL(url)
        if self.url.scheme != "https" or not self.url.host:
            raise ValueError("Calendar subscriptions require HTTPS")
        self.headers = {}
        self.snapshot: list[Item] | None = None

    def refresh(self, client: httpx.Client):
        response = client.get(self.url, headers=self.headers)
        if response.status_code == 304 and self.snapshot is not None:
            return
        if response.status_code != 200:
            raise ValueError("Expected a full calendar snapshot")
        self.snapshot = parse_feed(response.content)
        self.headers = {}
        if etag := response.headers.get("etag"):
            self.headers["If-None-Match"] = etag
        if modified := response.headers.get("last-modified"):
            self.headers["If-Modified-Since"] = modified


def sync(agenda: Agenda, client: httpx.Client, feeds: dict[str, Feed]):
    snapshots = {}
    for name, feed in sorted(feeds.items()):
        try:
            feed.refresh(client)
        except (httpx.HTTPError, ValueError, TypeError, RuntimeError, OverflowError) as error:
            # Parser and HTTP exceptions may contain private calendar content or URLs.
            logger.warning("Keeping last good %s feed (%s)", name, type(error).__name__)
        if feed.snapshot is not None:
            snapshots[name] = feed.snapshot
    if snapshots:
        agenda.reconcile("committed", snapshots)
