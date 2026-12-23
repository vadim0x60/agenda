from datetime import UTC, date, datetime, timedelta

from icalendar import Calendar, Event

from agenda.feeds import parse_feed
from agenda.locations import Visit, upcoming, visits
from agenda.rules import solars, warnings

NOW = datetime(2026, 3, 1, tzinfo=UTC)
END = datetime(2026, 4, 1, tzinfo=UTC)


def test_nested_all_day_stays_use_hotel_hours_unless_they_would_invert():
    inputs = []
    for title, start, end in [("Base", 1, 10), ("Hotel", 2, 6), ("Day trip", 3, 4)]:
        event = Event.new(summary=title, start=date(2026, 3, start), end=date(2026, 3, end))
        event.add("X-APPLE-STRUCTURED-LOCATION", "geo:51.7,5.3")
        inputs.append(("stays", Calendar.new(subcomponents=[event]).to_ical()))
    places = upcoming(visits(inputs, NOW, END, None), NOW, END)
    assert [(v.title, v.start.day, v.start.hour, v.end.day, v.end.hour) for v in places] == [
        ("Base", 1, 16, 2, 16),
        ("Hotel", 2, 16, 3, 0),
        ("Day trip", 3, 0, 4, 0),
        ("Hotel", 4, 0, 5, 11),
        ("Base", 5, 11, 9, 11),
    ]
    assert places[0].point == (51.7, 5.3)


def test_recurring_feed_across_dst_with_cancelled_occurrence():
    [entry] = parse_feed(b"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:weekly
DTSTART;TZID=America/New_York:20260301T090000
DTEND;TZID=America/New_York:20260301T093000
RRULE:FREQ=WEEKLY;COUNT=3
LOCATION:0\\;-2.4
END:VEVENT
BEGIN:VEVENT
UID:weekly
RECURRENCE-ID;TZID=America/New_York:20260308T090000
STATUS:CANCELLED
END:VEVENT
END:VCALENDAR
""")
    route = visits([("committed", entry.serialize())], NOW, END, None)
    assert [(v.start, v.point) for v in route] == [
        (datetime(2026, 3, 1, 14, tzinfo=UTC), (0, -2.4)),
        (datetime(2026, 3, 15, 13, tzinfo=UTC), (0, -2.4)),
    ]


def test_weather_thresholds_merge_identical_hours_and_include_exact_spillover():
    visit = Visit(NOW.replace(hour=10), NOW.replace(hour=11), "Walk", (0, 0), "walk", False)
    hourly = {
        "time": [NOW.replace(hour=h).timestamp() for h in (4, 5, 6, 7, 8, 9, 15, 16)],
        "temperature_2m": [10, 10, 10, 10, 30.5, 30.5, 10, 10],
        "relative_humidity_2m": [80, 80, 80, 80, 80, 10, 80, 80],
        "precipitation_probability": [100, 76, 0, 75, 95, None, 90, 99],
        "precipitation": [0, 0, 0.2, 0, 0, 0, 0, 0],
        "weather_code": [61, 71, 73, 61, 95, 0, 53, 77],
    }
    blocks = warnings([visit], NOW, lambda point: hourly)
    assert [(b.start.hour, b.end.hour, b.title) for b in blocks] == [
        (5, 7, "snow @Walk"),
        (8, 9, "+31° 80% thunderstorm @Walk"),
        (15, 16, "drizzle @Walk"),
    ]


def test_twilight_crossing_utc_midnight_is_one_event():
    start = NOW + timedelta(hours=22)
    visit = Visit(start, start + timedelta(hours=4), "East", (0, 89), "east", False)
    [dawn] = [b for b in solars([visit], NOW) if b.title == "sunrise"]
    assert dawn.start.day == 1 and dawn.end.day == 2
    assert timedelta(minutes=20) < dawn.end - dawn.start < timedelta(minutes=25)
