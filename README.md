# ridelog

A private ride log: every ride (Garmin outdoor, Zwift indoor) in one
SQLite file, and a static web page that reads it in the browser.

## Setup (once)

```bash
~/.pyenv/versions/3.11.13/bin/python -m venv .venv
.venv/bin/pip install -r requirements.txt
./make-app.sh        # builds ~/Applications/Rides.app
```

Save a Garmin Personal API key (create one at
<https://connect.garmin.com/app/settings/personalApiToken>) to
`~/.config/garmin/connect-personal-api-key` (`chmod 600`). Keys last at most a year;
Garmin emails about a week before expiry, then save the new key the same way.

## Everyday use

Click **Rides** (in ~/Applications, or drag it to the Dock). It opens your rides in the
browser right away, checks Garmin for new ones in the background, and adds them. Nothing
keeps running: the app stops a couple of minutes after you close the tab.
Log: `~/Library/Logs/Rides.log`.

Zwift rides reach Garmin Connect through the Zwift→Garmin link, so they come in too.
A ride that arrives twice (same start time and distance) is imported once.

## Where the data is

Everything lives in `~/Documents/Rides` (override with `RIDELOG_DATA`), never in this folder:

* `fit/` – original .fit files, the source of truth (`garmin/` and `zwift/` from the
  Dec 2026 export, `garmin-api/` for rides synced since)
* `rides.sqlite` – the database, rebuildable from `fit/` at any time (delete it, run `import`)

## Commands

| Command | What it does |
|---|---|
| `ride.py open` | What the Rides app runs: serve the app on localhost, sync on open, stop after the tab closes |
| `ride.py sync [--since YYYY-MM-DD]` | Download new activities from Garmin as original .fit files into `fit/garmin-api/`, then import them |
| `ride.py import [folder or .fit ...]` | Import .fit files; files already imported (same SHA-256) are skipped |
| `ride.py rebuild-segments` | Recompute segments and efforts from the database only |

## Database

| Table | Contents |
|---|---|
| `activities` | One row per ride: source (`zwift`/`garmin`, from the recording device), indoor flag, Zwift world, title, totals, power/HR/cadence averages, NP, bounding box, plus `extra` JSON with every other FIT session field |
| `records` | Every recorded sample: time, position, altitude, distance, speed, power, cadence, HR, temperature, L/R balance, `extra` JSON. Stored as scaled integers to keep the file small; query `records_v` for plain units |
| `laps`, `devices` | Laps and recording devices/sensors, each with `extra` JSON |
| `power_bests` | Best average power per ride for 1 s … 60 min |
| `segments`, `segment_efforts` | Segments and every time a ride went through one, ranked |
| `files` | Every .fit file seen, by SHA-256, and what became of it |

Missing data is NULL (Zwift's "0 bpm" heart rate is stored as NULL).

## Segments

Computed at import (and by `rebuild-segments`):

* **Climbs**: sections with at least 30 m of gain, 400 m length and 3% average grade.
* **Sprints**: the fastest flat 400 m of a ride, if clearly above the ride's average speed.
* A climb or sprint becomes a segment once it shows up on two or more rides
  (starts and ends within 80 m). Zwift worlds are handled the same way in their virtual coordinates.
* **Named segments** live in `segments.json` (name, world, start and end coordinates).
  Each segment page in the app shows the snippet to name it.
