# ridelog

A private ride log: every ride (Garmin outdoor, Zwift indoor) in one
SQLite file, and a static web page that reads it in the browser.

**Garmin API key expiry.** Garmin keys last up to a year and the API doesn't report the date, so the
app records it the first time it sees a key (a year from when the key file was saved) in
`~/.config/garmin/connect-personal-api-key.expires`. From three weeks before that date, or as soon as
Garmin refuses the key, a notice at the top of the app links to Garmin's key page and has a box to
paste the new key; it is checked with Garmin before it is saved, and the date resets. If you picked a
shorter life on Garmin's page, edit the date in that file.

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

Click **Rides** (in ~/Applications; keep it in the Dock). It is its own Mac app with its own
window: it opens your rides right away, checks Garmin for new ones in the background, and
adds them. Closing the window (or Cmd-Q) stops everything; nothing runs in between.
Back button in the top bar, Cmd-[ / Cmd-] or a two-finger swipe go back and forward (back restores where you
had scrolled). Cmd-R checks Garmin for new rides without restarting (Cmd-Shift-R reloads the page). Cmd+ / Cmd- / Cmd-0 zoom (remembered between launches). Cmd-S saves a PNG of the whole
page, top to bottom, to the Desktop.
`make-app.sh` builds it from `mac/Rides.swift` (needs Xcode's command line tools).
Log: `~/Library/Logs/Rides.log`.

Zwift rides reach Garmin Connect through the Zwift→Garmin link, so they come in too.
A ride that arrives twice (same start time and distance) is imported once.

## Where the data is

* `~/Documents/Rides/` – your rides: one flat folder of unique original .fit files, the
  source of truth. New rides from Garmin are checked against what you have (same file, or
  same start time and distance) and only added here if they are new. Override with `RIDELOG_FIT_DIR`.
* `~/Documents/Rides/rides-backup.sqlite` – a copy of the database, refreshed after every
  change, so iCloud has it. If the app data below is missing (new Mac), it is restored from here.
* `~/Library/Application Support/Ridelog/` – app data: `rides.sqlite` (rebuildable from the
  .fit files: delete it and run `ride.py import`), `titles.json` (ride names, which .fit
  files don't carry), the Dec 2026 export's manifest and `peloton-workouts.csv`.
  The live database stays out of iCloud because syncing a database while it is being
  written can corrupt it.

## Importing an archive of old rides

A ride-tracking service's bulk export has each
activity's original file as `.fit.gz`. In Dec 2026 the export was checked against Rides: rides
already here (same file, or a Garmin/Zwift/Peloton ride starting within 10 minutes) were
skipped, and older rides were added to `~/Documents/Rides`
as `<date>_<id>.fit`, with their original names. Rides recorded by someone else were
left out (recorded by someone else).

## Peloton

`ride.py import-peloton ~/Downloads/<name>_workouts.csv` adds cycling classes from
Peloton's workout CSV export (Peloton profile → Workouts → Download). The CSV only has
class totals (output, average watts, cadence, distance, heart rate), so Peloton rides have
no charts or map. Re-importing a newer export adds only new classes.

A one-time calibration fix was applied (Dec 2026): the Peloton read high, so average
watts and total output of classes before 2026 were multiplied by 0.75, which lines its
40–70 minute rides up with Zwift rides of the same length in the same years. The corrected
CSV is `peloton-workouts.csv`; the untouched export is `peloton-workouts.original.csv`.

**Second-by-second data** (`ride.py sync-peloton`, also run by every sync in the app):
`peloton.py` signs in to the API Peloton's own website uses (api.onepeloton.com; unofficial, so
it may change) and downloads each class's power, cadence, resistance, speed and heart rate.
Raw class data is kept in `~/Library/Application Support/Ridelog/peloton/`. Power before 2026
gets the same 0.75 fix. Sign-in: put your Peloton email and password in the Keychain once with
`security add-generic-password -s ridelog-peloton -a EMAIL -w`; the first run swaps them for a
renewable token (Keychain item `ridelog-peloton-token`), after which the password entry can be
deleted. Classes you deleted from Rides are listed, not re-added.

In the app, the Outdoor / Zwift / Peloton checkboxes at the top choose which rides count
in the ride list and trends.

## Commands

| Command | What it does |
|---|---|
| `ride.py serve` | What the Rides app runs: the local server plus sync, stopping with the app |
| `ride.py open` | The same in a browser tab instead, stopping a few minutes after the tab closes |
| `ride.py sync [--since YYYY-MM-DD]` | Download new activities from Garmin, keep the ones that are new rides in `~/Documents/Rides` |
| `ride.py import [folder or .fit ...]` | Import .fit files (default: `~/Documents/Rides`); files already imported (same SHA-256) are skipped, new rides are copied into `~/Documents/Rides` |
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
* **Descents**: the same search as climbs, downhill. Every segment is labelled by what the
  road actually does (climb ≥ 2%, descent ≤ −1%, otherwise flat or sprint).
* **Names** come from OpenStreetMap (road and town of each end, looked up once and cached in
  `places.json`); Zwift segments are named after the route you usually ride them on.
* **Kicks**: short steep pitches (200 m–1.2 km, 6%+ average, 15 m+ gain) are climbs too, so a
  long climb gets one segment from where it first kicks up to the top plus one per steep section.
  Flat road at either end of a climb is trimmed off.
* A climb or sprint becomes a segment once it shows up on two or more rides
  (starts and ends within 80 m). Zwift worlds are handled the same way in their virtual coordinates.
* **Named segments** live in `segments.json` (name, world, start and end coordinates).
  Each segment page in the app shows the snippet to name it. Climb pages show an elevation
  profile coloured by gradient; hover it or the route on the map for the gradient at that spot.
  It includes Zwift's own KOM climbs (start, end and length taken from the MIT-licensed
  [zwift-data](https://github.com/andipaetzold/zwift-data) package) and the Alpe du Zwift bends.
* **Your own named segments** (real roads) go in `~/Library/Application Support/Ridelog/my-segments.json`,
  same format, so no real places end up in the repo. `"via": [lat, lon]` forces the route through a
  point; `{"hide": true, "start": …, "end": …}` removes an auto segment.
* **Climb Portal climbs** come from ride titles ("Climb Portal: Mt Fuji at 100% Elevation"):
  bottom of the climb to its highest point, a segment even if ridden once. One segment per climb
  whichever world you entered it from (efforts come from the ride titles); no auto segments on them.
* **Big climbs ridden once**: auto segments normally need two rides, but an outdoor climb gaining
  100 m+, or a steep pitch (6%+) gaining 50 m+, is a segment after one ride.
* **Overlaps** (`prune` in `segments.py`): one segment per stretch of road. An auto segment is
  dropped if it is the same stretch as one already kept, a piece of a longer climb (unless it is a
  kick at least 2% steeper than it, at most two per climb; outdoors also kept if two rides did the
  piece without the whole), the same climb plus lead-in road, or half-overlaps a busier one. Every
  rebuild prints what it dropped and checks the result for pairs still sharing most of their road.
  In Zwift only Zwift's own sprints are used. Efforts count every lap, and only in the segment's
  direction.
