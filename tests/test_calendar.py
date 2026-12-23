from datetime import UTC, datetime, timedelta
from xml.etree import ElementTree as ET

import httpx
import pytest
from icalendar import Calendar

from agenda.dav import Agenda
from agenda.feeds import Feed, sync
from agenda.worker import Worker

NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
VISIT = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test//EN
BEGIN:VEVENT
UID:trip
DTSTAMP:20261223T120000Z
DTSTART:20261225T000000Z
DTEND:20261226T000000Z
SUMMARY:Trip
LOCATION:Copenhagen
END:VEVENT
END:VCALENDAR
"""


def client(app):
    return httpx.Client(
        transport=httpx.WSGITransport(app=app),
        base_url="https://example.test/agenda/",
        auth=("agenda", "test"),
    )


def events(dav, name):
    response = dav.get(f"{name}/")
    response.raise_for_status()
    return Calendar.from_ical(response.content).events


def test_calendar_discovery_and_one_sample_per_calendar(tmp_path):
    app = Agenda(tmp_path, "test", demo=True)
    with client(app) as dav:
        assert dav.get("log/", auth=None).status_code == 401
        assert dav.get("log/", auth=("agenda", "wrong")).status_code == 401
        assert "calendar-access" in dav.options("https://example.test/").headers["DAV"]
        response = dav.request(
            "PROPFIND",
            "",
            headers={"Depth": "1"},
            content="""
          <propfind xmlns="DAV:"><prop><displayname/><current-user-privilege-set/>
          <resourcetype/></prop></propfind>""",
        )
        assert response.status_code == 207
        calendars = {}
        for node in ET.fromstring(response.content):
            if node.find(".//{urn:ietf:params:xml:ns:caldav}calendar") is None:
                continue
            name = node.findtext(".//{DAV:}displayname")
            calendars[name] = node.find(".//{DAV:}write") is not None
            [sample] = events(dav, name.lstrip("#"))
            assert sample["SUMMARY"].startswith("Test: ")
            assert sample["DTSTART"].to_ical().endswith(b"Z")
            assert sample.start.date() == sample["DTSTAMP"].dt.date() + timedelta(days=1)
            assert "LOCATION" not in sample
        assert calendars == {
            "committed": True,
            "uncommitted": True,
            "crucial": True,
            "log": True,
            "stays": True,
            "#sun": False,
            "#weather": False,
        }
        assert not app.changed.is_set()


def test_renaming_an_existing_calendar_preserves_its_events(tmp_path):
    old = tmp_path / "collection-root" / "agenda" / "commited"
    old.mkdir(parents=True)
    (old / ".Radicale.props").write_text('{"tag":"VCALENDAR","D:displayname":"commited"}')
    (old / "trip.ics").write_text(VISIT)

    with client(Agenda(tmp_path, "test", demo=True)) as dav:
        calendar = Calendar.from_ical(dav.get("committed/").content)
        assert calendar["X-WR-CALNAME"] == "committed"
        [trip] = calendar.events
        assert trip["UID"] == "trip"


def test_write_notifications_permissions_and_restart(tmp_path):
    app = Agenda(tmp_path, "test", demo=True)
    with client(app) as dav:
        assert dav.put("sun/new.ics", content=VISIT).status_code == 403
        assert dav.delete("weather/sample.ics").status_code == 403
        assert dav.delete("crucial/").status_code == 403
        assert not app.changed.is_set()

        assert dav.put("committed/t.ics", content=VISIT).status_code == 201
        assert app.changed.is_set()
        app.changed.clear()
        moved = dav.request(
            "MOVE",
            "committed/t.ics",
            headers={"Destination": "https://example.test/agenda/stays/t.ics"},
        )
        assert moved.status_code == 201
        assert app.changed.is_set()
        app.changed.clear()
        assert dav.delete("log/sample.ics").is_success
        assert app.changed.is_set()
        etag = dav.get("sun/sample.ics").headers["etag"]

    with client(Agenda(tmp_path, "test", demo=True)) as dav:
        assert not events(dav, "log")
        assert len(events(dav, "committed")) == 1
        assert {str(e["UID"]) for e in events(dav, "stays")} == {"sample-stays@agenda", "trip"}
        assert dav.get("sun/sample.ics").headers["etag"] == etag


def test_feed_snapshots_are_conditional_independent_and_safe_on_failure(tmp_path, caplog):
    app = Agenda(tmp_path, "test", demo=True)
    feeds = {name: Feed(f"https://example.test/{name}?token=private") for name in ("a", "b")}
    empty = "BEGIN:VCALENDAR\nVERSION:2.0\nEND:VCALENDAR\n"
    second = VISIT.replace("UID:trip", "UID:second").replace("SUMMARY:Trip", "SUMMARY:Other")
    changed = second.replace("SUMMARY:Other", "SUMMARY:Revised")
    validators = {"ETag": '"v1"', "Last-Modified": "Wed, 23 Dec 2026 10:00:00 GMT"}
    responses = {"/a": (200, VISIT), "/b": (200, second)}
    requests = []

    def serve(request):
        requests.append(request)
        status, text = responses[request.url.path]
        return httpx.Response(status, text=text, headers=validators)

    with client(app) as dav, httpx.Client(transport=httpx.MockTransport(serve)) as http:

        def titles():
            return sorted(str(e["SUMMARY"]) for e in events(dav, "committed"))

        sync(app, http, feeds)
        assert titles() == ["Other", "Test: Team meeting", "Trip"]
        responses.update({"/a": (304, ""), "/b": (200, changed)})
        sync(app, http, feeds)
        assert requests[2].headers["If-None-Match"] == '"v1"'
        assert requests[2].headers["If-Modified-Since"] == validators["Last-Modified"]
        assert titles() == ["Revised", "Test: Team meeting", "Trip"]

        responses.update({"/a": (503, ""), "/b": (200, VISIT.replace("20261225T000000Z", "bad"))})
        sync(app, http, feeds)
        assert titles() == ["Revised", "Test: Team meeting", "Trip"]
        assert "token=private" not in caplog.text

        # After a restart there is no in-memory copy of A. Only B may be pruned.
        feeds["a"] = Feed("https://example.test/a")
        responses["/b"] = (200, empty)
        sync(app, http, feeds)
        assert titles() == ["Test: Team meeting", "Trip"]
        responses.update({"/a": (200, VISIT), "/b": (200, VISIT)})
        sync(app, http, feeds)
        assert titles() == ["Test: Team meeting", "Trip"]
        responses["/a"] = (200, empty)
        responses["/b"] = (304, "")
        sync(app, http, feeds)
        assert titles() == ["Test: Team meeting", "Trip"]
        responses["/b"] = (200, VISIT.replace("SUMMARY:Trip", "STATUS:CANCELLED"))
        sync(app, http, feeds)
        assert titles() == ["Test: Team meeting"]


def test_imports_apply_rules_and_leave_rsvps_to_fastmail(tmp_path):
    app = Agenda(tmp_path, "test")
    feeds = {"fastmail": Feed("https://example.test/invitations")}
    # Outside the five-day weather window, within the 50-day sunlight window.
    invite = (
        VISIT.replace("20261225", "20270115")
        .replace("20261226", "20270116")
        .replace(
            "LOCATION:Copenhagen",
            "GEO:55.68;12.57\nORGANIZER:mailto:host@example.test\nATTENDEE:mailto:me@example.test",
        )
    )
    requests = []

    def serve(request):
        requests.append(request.url.host)
        return httpx.Response(200, text=invite)

    with client(app) as dav, httpx.Client(transport=httpx.MockTransport(serve)) as http:
        worker = Worker(app, http, feeds)
        worker.refresh(NOW, scheduled=True)
        [event] = events(dav, "committed")
        assert "ORGANIZER" not in event and "ATTENDEE" not in event
        assert len(events(dav, "sun")) == 3
        worker.refresh(NOW, scheduled=False)
        assert requests == ["example.test"]


def test_edit_refreshes_both_calendars_without_rewriting_unchanged_events(tmp_path):
    requests = []

    def lookup(request):
        requests.append(request.url.host)
        if request.url.host == "photon.komoot.io":
            assert request.url.params["q"] == "Copenhagen"
            return httpx.Response(
                200, json={"features": [{"geometry": {"coordinates": [12.57, 55.68]}}]}
            )
        assert float(request.url.params["latitude"]) == 55.68
        assert float(request.url.params["longitude"]) == 12.57
        return httpx.Response(
            200,
            json={
                "hourly": {
                    "time": [datetime(2026, 12, 25, 10, tzinfo=UTC).timestamp()],
                    "temperature_2m": [5],
                    "relative_humidity_2m": [75],
                    "precipitation_probability": [85],
                    "precipitation": [0],
                    "weather_code": [71],
                }
            },
        )

    app = Agenda(tmp_path, "test")
    with client(app) as dav, httpx.Client(transport=httpx.MockTransport(lookup)) as http:
        worker = Worker(app, http, {})
        assert dav.put("committed/t.ics", content=VISIT).status_code == 201
        app.changed.clear()
        worker.refresh(NOW, scheduled=False)
        solar = {str(e["SUMMARY"]): e for e in events(dav, "sun")}
        assert set(solar) == {"sunrise", "sunset", "lights off"}
        # Copenhagen's midwinter sunrise is around 07:39 UTC, sunset around 14:40 UTC.
        assert solar["sunrise"].end.strftime("%H:%M") in {"07:38", "07:39", "07:40"}
        assert solar["sunset"].start.strftime("%H:%M") in {"14:39", "14:40", "14:41"}
        assert solar["sunrise"].end - solar["lights off"].start == timedelta(hours=9, minutes=30)
        [warning] = events(dav, "weather")
        assert warning["SUMMARY"] == "snow @Trip"
        etag = dav.get("sun/").headers["etag"]
        assert not app.changed.is_set()

        edited = VISIT.replace("SUMMARY:Trip", "SUMMARY:Walk")
        assert dav.put("committed/t.ics", content=edited).is_success
        worker.refresh(NOW + timedelta(minutes=1), scheduled=False)
        assert requests == ["photon.komoot.io", "api.open-meteo.com"]
        assert dav.get("sun/").headers["etag"] == etag
        [updated] = events(dav, "weather")
        assert updated["UID"] == warning["UID"] and updated["SUMMARY"] == "snow @Walk"

        def offline(request):
            return httpx.Response(503)

        with httpx.Client(transport=httpx.MockTransport(offline)) as unavailable:
            worker.client = unavailable
            with pytest.raises(httpx.HTTPStatusError):
                worker.refresh(NOW, scheduled=True)
            assert events(dav, "weather")[0]["SUMMARY"] == "snow @Walk"
        assert dav.delete("committed/t.ics").is_success
        worker.refresh(NOW, scheduled=False)
        assert not events(dav, "sun") and not events(dav, "weather")
