# ridelog

A private ride log: every ride (Garmin outdoor, Zwift indoor) in one
SQLite file, and a static web page that reads it in the browser.

## Setup (once)

```bash
~/.pyenv/versions/3.11.13/bin/python -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## Everyday use

```bash
.venv/bin/python ride.py sync     # pull new rides from Garmin Connect, import, recompute segments
.venv/bin/python ride.py serve    # open http://localhost:8000
```

Zwift rides reach Garmin Connect through the Zwift→Garmin link, so `sync` picks up both.
A ride that arrives twice (same start time and distance) is imported once.

### Garmin API key

`sync` uses Garmin's Personal API. Create a key at
<https://connect.garmin.com/app/settings/personalApiToken> and save it:

```bash
mkdir -p ~/.config/garmin && pbpaste > ~/.config/garmin/connect-personal-api-key && chmod 600 ~/.config/garmin/connect-personal-api-key
```

Keys last at most one year (you pick 30 days to 1 year). Garmin emails about a week
before it expires; make a new one and save it the same way. Each `sync` swaps the key
for a 24-hour access token, so nothing else needs refreshing.

## Commands

| Command | What it does |
|---|---|
| `ride.py sync [--since YYYY-MM-DD]` | Download new activities from Garmin as original .fit files into `$RIDELOG_FIT_DIR/garmin-api/`, then import them |
| `ride.py import [folder or .fit ...]` | Import .fit files; files already imported (same SHA-256) are skipped |
| `ride.py rebuild-segments` | Recompute segments and efforts from the database only |
| `ride.py serve` | Serve the app and `rides.sqlite` on localhost |

Original .fit files are the source of truth; `data/rides.sqlite` can always be rebuilt
from them (delete it and run `import`). They live in `data/raw/` unless
`RIDELOG_FIT_DIR` points elsewhere, for example iCloud Drive:

```bash
export RIDELOG_FIT_DIR=~/Library/Mobile\ Documents/com~apple~CloudDocs/Rides
```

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
