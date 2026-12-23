# agenda

*When you're a snowflake so unique Google Calendar doesn't cut it.*

Agenda is a single-user CalDAV server built on Radicale. Apple Calendar is the
interface. Agenda recalculates daylight, lights-off times and weather warnings as soon
as it receives an edit.

## Try the demo locally

From the repository root, run this with [uv](https://docs.astral.sh/uv/):

```sh
uv run --frozen python -m agenda --demo
```

In a second terminal, run the following command. Enter the password from
`.data/demo/password` when prompted. If you set `AGENDA_PASSWORD`, use that instead.

```sh
curl -fsS --user agenda http://127.0.0.1:5232/agenda/committed/
```

Look for `SUMMARY:Test: Team meeting`. On first launch, Agenda creates one test
event per calendar for the following day (UTC). Restarting preserves edits and
deletions. The demo ignores external calendar feeds and keeps its data separate
from your live calendars.

- Edit `uncommitted`, `committed`, `crucial`, `log` and `stays`.
- View `#sun` and `#weather`. Only Agenda writes to these calendars.

## Connect Apple Calendar over HTTPS

Keep the HTTP port private. macOS Calendar rejected plain HTTP in testing.
Serve Agenda at the root of a hostname your devices can reach, with a certificate
they trust. For example, point your domain at the server and use this Caddyfile
on the same machine:

```caddyfile
calendar.example.com {
    reverse_proxy 127.0.0.1:5232
}
```

With another proxy, forward all DAV methods, preserve `Host` and `Authorization`,
and set `X-Forwarded-Proto: https`. Agenda handles `/.well-known/caldav` itself.

Add Agenda as a separate account alongside your existing calendars. Use your
hostname, username `agenda` and the same password as above. For manual setup,
use path `/agenda/` and SSL on port 443.

- Mac: Calendar → Add Account → Other CalDAV Account → Manual.
- iPhone: Settings → Apps → Calendar → Calendar Accounts → Add Account → Other → Add CalDAV Account.

Both iOS simulators left the CalDAV account inactive after login. On iOS 26.5,
Calendar displayed all seven calendars as **read-only subscriptions**. Choose
**Add Subscribed Calendar** and enter one URL per calendar, for example
`https://calendar.example.com/agenda/committed/`. Omit `#` for `sun` and `weather`.
Enter the credentials separately when prompted. Apple Calendar fetches updates
on its own schedule.

**Upgrading from MetaCalendar's spelling:** Agenda renames its local `commited`
and `uncommited` calendars to `committed` and `uncommitted` on startup, keeping
their events. Update individual subscriptions to use the new URLs. The old URLs
do not redirect. This does not import or change any Google Calendar data.

## Try the location rules

The samples have no location. Add a two-day all-day event in `stays` next week
with location `55.68;12.57` (Copenhagen). Refresh `#sun` to see `sunrise` on the
second day and `lights off` 9 hours and 30 minutes before sunrise. Delete the stay
and refresh again to see those entries disappear.

Agenda uses the next ten locations from the editable calendars. Multi-day all-day
stays run from 16:00 on the first displayed date to 11:00 on the last (UTC).
Shorter stays take priority during overlaps. Astral computes daylight locally up
to 50 days ahead. For the next five days, Agenda checks for heat and precipitation
within four hours of each visit.

**Location privacy:** Agenda sends plain-text locations to Photon for geocoding
and coordinates to Open-Meteo for forecasts. Explicit coordinates bypass Photon.
This applies in demo mode too.

## Run with your own data

Stop the demo. Set a strong `AGENDA_PASSWORD` in the service environment and run
`uv run --frozen python -m agenda`. The seven calendars start empty. Back up
`.data/live` separately from `.data/demo`.

- `AGENDA_DATA_DIR` changes the parent directory for both stores.
- `AGENDA_HOST` and `PORT` change the default listener (`127.0.0.1:5232`).
- `AGENDA_ICS_<NAME>` adds a one-way subscription. Set each variable, such as
  `AGENDA_ICS_FASTMAIL`, `AGENDA_ICS_FACEBOOK` or `AGENDA_ICS_LUMA`, to a direct
  HTTPS calendar feed URL. Keep these URLs secret.

Agenda copies feed events into `committed`, refreshes feeds and forecasts every
15 minutes and keeps the last good copy if a fetch fails. Edit imports at their
source and handle invitations and RSVPs in Fastmail.

Run tests with `uv run --frozen pytest`.
