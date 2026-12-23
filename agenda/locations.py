import re
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from itertools import pairwise

import recurring_ical_events
from icalendar import Calendar, Event

Point = tuple[float, float]
NUMBER = r"([+-]?\d+(?:\.\d+)?)"
COORDINATES = re.compile(rf"{NUMBER}\s*;\s*{NUMBER}")
APPLE_GEO = re.compile(rf"geo:{NUMBER},{NUMBER}", re.IGNORECASE)


@dataclass(frozen=True)
class Visit:
    start: datetime
    end: datetime
    title: str
    point: Point
    key: str
    stay: bool


def coordinates(event: Event, geocode) -> Point | None:
    location = str(event.get("LOCATION", "")).strip()
    apple = str(event.get("X-APPLE-STRUCTURED-LOCATION", ""))
    if geo := event.get("GEO"):
        point = geo.latitude, geo.longitude
    elif match := APPLE_GEO.match(apple) or COORDINATES.search(location):
        point = float(match[1]), float(match[2])
    elif location and "://" not in location:
        point = geocode(location)
    else:
        return None
    if point and -90 <= point[0] <= 90 and -180 <= point[1] <= 180:
        return point
    return None


def utc(value: date) -> datetime:
    if not isinstance(value, datetime):
        return datetime.combine(value, time.min, UTC)
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def visits(inputs: list[tuple[str, str]], now: datetime, until: datetime, geocode) -> list[Visit]:
    result = []
    for name, text in inputs:
        calendar = Calendar.from_ical(text)
        if not any(
            "LOCATION" in e or "GEO" in e or "X-APPLE-STRUCTURED-LOCATION" in e
            for e in calendar.events
        ):
            continue
        for event in recurring_ical_events.of(calendar).between(now, until):
            if event.get("STATUS") == "CANCELLED":
                continue
            point = coordinates(event, geocode)
            if not point:
                continue
            start, end = utc(event.start), utc(event.end)
            if name == "stays" and not isinstance(event.start, datetime):
                check_in, check_out = start + timedelta(hours=16), end - timedelta(hours=13)
                if check_in < check_out:
                    start, end = check_in, check_out
            result.append(
                Visit(
                    start,
                    end,
                    str(event.get("SUMMARY", "")),
                    point,
                    f"{event['UID']}:{event['RECURRENCE-ID'].dt}",
                    name == "stays",
                )
            )
    return result


def resolve_stays(stays: list[Visit]) -> list[Visit]:
    """Give each interval to the shortest stay covering it, then rejoin adjacent pieces."""
    by_duration = sorted(stays, key=lambda stay: stay.end - stay.start)
    boundaries = sorted({t for stay in stays for t in (stay.start, stay.end)})
    result = []
    previous = None
    for a, b in pairwise(boundaries):
        winner = next((s for s in by_duration if s.start <= a and b <= s.end), None)
        if winner is not None:
            if winner is previous:
                result[-1] = replace(result[-1], end=b)
            else:
                result.append(replace(winner, start=a, end=b))
        previous = winner
    return result


def upcoming(itinerary: list[Visit], now: datetime, until: datetime) -> list[Visit]:
    active = [v for v in itinerary if v.start < until and v.end >= now]
    places = [v for v in active if not v.stay]
    places.extend(resolve_stays([v for v in active if v.stay]))
    places.sort(key=lambda v: v.start + (v.end - v.start) / 2)
    return [v for v in places if v.start < until and v.end >= now][:10]
