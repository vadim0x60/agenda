import math
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta, timezone
from uuid import NAMESPACE_URL, uuid5

from astral import Observer
from astral.sun import dawn, dusk, sunrise, sunset
from icalendar import Event

from .dav import resource
from .locations import Visit, upcoming

SUN_HORIZON = timedelta(days=50)
WEATHER_HORIZON = timedelta(days=5)
SPILLOVER = timedelta(hours=4)
HOUR = timedelta(hours=1)


@dataclass(frozen=True)
class Block:
    start: datetime
    end: datetime
    title: str
    key: str

    def as_item(self, name: str, now: datetime):
        event = Event.new(
            summary=self.title,
            start=self.start,
            end=self.end if self.end > self.start else None,
            uid=f"{uuid5(NAMESPACE_URL, self.key)}@agenda",
            stamp=now,
            transparency="TRANSPARENT",
        )
        return resource(name, event)


def join(blocks: list[Block]) -> list[Block]:
    joined = []
    for block in sorted(blocks, key=lambda b: b.start + (b.end - b.start) / 2):
        if joined and joined[-1].title == block.title and joined[-1].end >= block.start:
            last = joined[-1]
            joined[-1] = replace(
                last, start=min(last.start, block.start), end=max(last.end, block.end)
            )
        else:
            joined.append(block)
    return joined


def solars(itinerary: list[Visit], now: datetime) -> list[Block]:
    until = now + SUN_HORIZON
    blocks = []
    for visit in upcoming(itinerary, now, until):
        observer = Observer(*visit.point)
        # Use the observer's solar day so a twilight spanning UTC midnight stays together.
        zone = timezone(timedelta(hours=round(observer.longitude / 15)))
        day = max(visit.start, now).astimezone(zone).date()
        while day <= min(visit.end, until).astimezone(zone).date():
            for title, begin, finish in (("sunrise", dawn, sunrise), ("sunset", sunset, dusk)):
                try:
                    start = begin(observer, day, tzinfo=zone).astimezone(UTC)
                    end = finish(observer, day, tzinfo=zone).astimezone(UTC)
                except ValueError:  # No crossing at this latitude on this day.
                    continue
                start = max(start.replace(microsecond=0), visit.start)
                end = min(end.replace(microsecond=0), visit.end, until)
                if end <= max(start, now):
                    continue
                key = f"{visit.key}:{day}:{title}"
                blocks.append(Block(start, end, title, key))
                if title == "sunrise":
                    at = end - 9.5 * HOUR
                    if at > now:
                        blocks.append(Block(at, at, "lights off", f"{key}:lights off"))
            day += timedelta(days=1)
    return join(blocks)


def wet_bulb(celsius: float, humidity: float) -> float:
    # Stull's approximation takes relative humidity in percent.
    return (
        celsius * math.atan(0.151977 * math.sqrt(humidity + 8.313659))
        + math.atan(celsius + humidity)
        - math.atan(humidity - 1.676331)
        + 0.00391838 * humidity**1.5 * math.atan(0.023101 * humidity)
        - 4.686035
    )


PRECIPITATION = {
    code: description
    for description, codes in {
        "drizzle": (51, 53, 55),
        "freezing drizzle": (56, 57),
        "rain": (61, 63, 65),
        "freezing rain": (66, 67),
        "snow": (71, 73, 75),
        "snow grains": (77,),
        "rain showers": (80, 81, 82),
        "snow showers": (85, 86),
        "thunderstorm": (95,),
        "thunderstorm with hail": (96, 99),
    }.items()
    for code in codes
}
HOURLY = (
    "temperature_2m",
    "relative_humidity_2m",
    "precipitation_probability",
    "precipitation",
    "weather_code",
)


def warnings(itinerary: list[Visit], now: datetime, forecast) -> list[Block]:
    until = now + WEATHER_HORIZON
    result = []
    for visit in upcoming(itinerary, now, until):
        hourly = forecast(visit.point)
        if not hourly["time"]:
            raise ValueError("Empty forecast")
        local = []
        rows = zip(hourly["time"], *(hourly[k] for k in HOURLY), strict=True)
        for stamp, temp, humidity, probability, amount, code in rows:
            parts = []
            if temp is not None and humidity is not None and wet_bulb(temp, humidity) > 19:
                parts.append(f"{math.floor(temp + 0.5):+}° {math.floor(humidity + 0.5)}%")
            if (probability or 0) > 75 or (amount or 0) > 0:
                parts.append(PRECIPITATION.get(code, "rain"))
            if parts:
                start = datetime.fromtimestamp(stamp, UTC)
                title = f"{' '.join(parts)} @{visit.title}"
                local.append(Block(start, start + HOUR, title, f"{visit.key}:weather:{stamp}"))
        result.extend(
            block
            for block in join(local)
            if block.start < until
            and block.end > now
            and block.start <= visit.end + SPILLOVER
            and block.end >= visit.start - SPILLOVER
        )
    return result
