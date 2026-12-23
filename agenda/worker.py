import logging
import time
from datetime import UTC, datetime

import httpx

from .dav import Agenda
from .feeds import Feed, sync
from .locations import Point, visits
from .rules import HOURLY, SUN_HORIZON, solars, warnings

logger = logging.getLogger(__name__)


class Worker:
    def __init__(self, agenda: Agenda, client: httpx.Client, feeds: dict[str, Feed]):
        self.agenda = agenda
        self.client = client
        self.feeds = feeds
        self.addresses = {}
        self.forecasts = {}

    def geocode(self, address: str) -> Point | None:
        if address not in self.addresses:
            response = self.client.get(
                "https://photon.komoot.io/api/", params={"q": address, "limit": 1}
            )
            response.raise_for_status()
            features = response.json()["features"]
            if features:
                lon, lat = features[0]["geometry"]["coordinates"]
                self.addresses[address] = lat, lon
            else:
                self.addresses[address] = None
        return self.addresses[address]

    def forecast(self, point: Point):
        if point not in self.forecasts:
            response = self.client.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": point[0],
                    "longitude": point[1],
                    "hourly": ",".join(HOURLY),
                    "timezone": "GMT",
                    "timeformat": "unixtime",
                    "forecast_days": 6,
                },
            )
            response.raise_for_status()
            self.forecasts[point] = response.json()["hourly"]
        return self.forecasts[point]

    def refresh(self, now: datetime, *, scheduled: bool):
        if scheduled:
            sync(self.agenda, self.client, self.feeds)
            self.forecasts.clear()
        until = now + SUN_HORIZON
        itinerary = visits(self.agenda.inputs(now, until), now, until, self.geocode)
        sun = [b.as_item("sun", now) for b in solars(itinerary, now)]
        self.agenda.reconcile("sun", {"solar": sun})
        weather = [b.as_item("weather", now) for b in warnings(itinerary, now, self.forecast)]
        self.agenda.reconcile("weather", {"forecast": weather})

    def run(self):
        deadline = 0
        recheck = 0
        while True:
            self.agenda.changed.wait(max(0, deadline - time.monotonic()))
            # Clear before taking the snapshot: edits during a refresh trigger another pass.
            self.agenda.changed.clear()
            now = time.monotonic()
            scheduled = now >= deadline
            if scheduled:
                deadline = now + 15 * 60
            if now >= recheck:
                self.addresses.clear()
                recheck = now + 12 * 3600
            try:
                self.refresh(datetime.now(UTC), scheduled=scheduled)
            except Exception as error:
                # Keep the worker alive, with a traceback but no request URL or calendar data.
                redacted = RuntimeError(type(error).__name__).with_traceback(error.__traceback__)
                logger.exception("Calendar refresh failed; will retry", exc_info=redacted)
