# Rides

A private ride log for the Mac. Every ride (Garmin outdoor rides, Zwift, Peloton classes) goes
into one SQLite file on your own computer, and a small Mac app shows them: maps, charts, power
curves, segments with leaderboards of your own efforts, trends over the years, and a route planner.
Nothing is uploaded anywhere.

## Features

**Rides list.** Every ride with date, distance, time, climbing, power and heart rate. Filter by
where it was ridden: outdoors, Peloton, Zwift, a single Zwift world or Climb Portal climbs. The
Outdoor / Peloton / Zwift checkboxes at the top apply everywhere in the app (rides, trends and
segments), and the "where" menu beside a list narrows it further.

**Ride page.** Map of the route (Zwift rides on the world's own map), with speed, power, heart
rate, cadence and elevation charts that stay pinned while the page scrolls. Hover a chart to see
the spot on the map. Below them: the segments the ride went through (with your rank on each),
best power from 1 s to 60 min, and laps. Columns the ride has no data for are hidden.

**Trends.** A heat map of everywhere you've ridden, distance and time per week, month or year
(click a bar for those rides), an FTP estimate over time, best efforts over time, average cadence
and your best power curve.

**Segments.** Climbs, descents and sprints found automatically from your own rides (see
[How segments are found](#how-segments-are-found)), plus named ones. Each segment page has an
elevation profile coloured by gradient, your time on it over the years and every effort, ranked.

**Route planner** (Plan tab). Click the map to add points; the route between them follows bike
paths and quiet roads, using [BRouter](https://github.com/abrensch/brouter). Drag a point and the
route follows it live; click a point to remove it. Four routing styles: bike paths and quiet roads,
road bike, safest (most bike paths) and gravel. The route is coloured by road vs trail or bike path,
and drawn solid, dashed or dotted for paved, unpaved and unknown surface, with a legend giving the
distance of each and an elevation profile. Routes are saved as GPX files in
iCloud Drive › Rides › Routes, ready to import into Garmin Connect as a course.

BRouter runs on your Mac, so routes come back in a few hundred milliseconds. Nothing is downloaded
until you plan a route: the first route sets up Java and BRouter (about 190 MB), and map data comes
in 5° squares (30–120 MB each) fetched the first time you route in that square. Squares are
refreshed after 30 days and deleted after 60 days without a route in them. Until a download is
done the planner uses the public server at brouter.de.

**Garmin sync.** New rides come in from Garmin Connect when the app opens (and with Cmd-R).
Zwift rides reach Garmin through Zwift's own link, so they come in too; a ride that arrives
twice is imported once. Zwift Climb Portal rides, which Garmin only calls "Virtual Cycling", are
recognised by the shape of their elevation profile and named after the climb.

**Peloton.** Classes come from Peloton's workout export and, second by second, from the API
Peloton's own website uses (see [Peloton](#peloton)).

**Import page.** One place to set up where rides come from: the Garmin key (with the steps to
make one, and a notice on every page while it's missing), Zwift (through Garmin, from Zwift's
folder on this Mac, or .fit files you pick), Peloton sign-in and its workouts CSV, and any other
.fit, .fit.gz or .zip export. Each shows how many rides came from it.

**Units.** Miles and feet or kilometres and metres, from the button at the top right.

**Maps** are OpenStreetMap, shown in grey so routes stand out. Map tiles are greyed once by the
app and kept on disk, so zooming is quick and places you've seen load instantly.

## Setup (once)

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
./make-app.sh        # builds ~/Applications/Rides.app (needs Xcode's command line tools)
```

Then open the app's Import page and paste a Garmin Personal API key (create one at
<https://connect.garmin.com/app/settings/personalApiToken>); it is saved to
`~/.config/garmin/connect-personal-api-key` (`chmod 600`). Keys last at most a year and the API
doesn't report the expiry date, so the app records it the first time it sees a key, in
`~/.config/garmin/connect-personal-api-key.expires`. From three weeks before that date, or as soon
as Garmin refuses the key, a notice at the top of the app links to Garmin's key page and has a box
to paste the new key; it is checked with Garmin before it is saved.

## Everyday use

Open **Rides** from ~/Applications (keep it in the Dock). It is its own Mac app with its own
window: it opens your rides right away, checks Garmin for new ones in the background, and adds
them. Closing the window (or Cmd-Q) stops everything; nothing runs in between.

* Back button, Cmd-[ / Cmd-] or a two-finger swipe go back and forward (back restores where you had scrolled).
* Cmd-R checks Garmin for new rides; Rides › Reload Page reloads the page.
* Cmd+ / Cmd- / Cmd-0 zoom (remembered between launches).
* Cmd-S saves a PNG of the whole page to the Desktop.
* Log: `~/Library/Logs/Rides.log`.

## Where the data is

Nothing personal is kept in this code folder.

**iCloud Drive › Rides** holds everything the database is made from, as plain files, so iCloud
keeps it safe (set `RIDES_SYNC_DIR` to use another folder; without iCloud Drive it is
`~/Documents/Rides`):

* `Activities/` – the original .fit files, one per ride. New rides are added only if they are new
  (not the same file, or the same start time and distance).
* `Activities/Peloton/` – `workouts.csv` and one file per class with its second-by-second data.
* `Routes/` – planned routes, as GPX.
* `titles.json` – ride names, which .fit files don't carry.
* `my-segments.json` – your own named segments.

**`~/Library/Application Support/Rides/`** stays on this Mac: the database (`rides.sqlite`), place
names, map tiles and the planner's router. The database is kept out of iCloud because syncing one
while it is being written can corrupt it. If it's missing (a new Mac), the app makes it again from
iCloud Drive when it opens; `ride.py rebuild` does the same by hand. That takes a few
minutes, as iCloud may have to download the files first.

## Importing an archive of old rides

`ride.py import FOLDER` adds every .fit file in a folder (for example an export from another
ride-tracking service, with the `.fit.gz` files unpacked). Files already imported (same SHA-256)
and rides already here are skipped; new ones are copied into iCloud Drive › Rides.

## Peloton

`ride.py import-peloton ~/Downloads/<name>_workouts.csv` adds cycling classes from Peloton's
workout CSV export (Peloton profile → Workouts → Download). The CSV only has class totals, so
these classes have no charts or map until the second-by-second data below is fetched.
Re-importing a newer export adds only classes newer than the ones you have.

**Second-by-second data** (`ride.py sync-peloton`, also run by every sync in the app): `peloton.py`
signs in to the API Peloton's own website uses (api.onepeloton.com; unofficial, so it may change)
and downloads each class's power, cadence, resistance, speed and heart rate. Sign in on the
Import page: the password is used once and only the renewable token Peloton gives back is kept
(Keychain item `rides-peloton-token`). From the command line, put your email and password in the
Keychain instead with `security add-generic-password -s rides-peloton -a EMAIL -w`; the first run
swaps them for the token, after which the password entry can be deleted. Classes you deleted from Rides are not re-added.

## Commands

| Command | What it does |
|---|---|
| `ride.py serve` | What the Rides app runs: the local server plus sync, stopping with the app |
| `ride.py open` | The same in a browser tab instead, stopping a few minutes after the tab closes |
| `ride.py sync [--since YYYY-MM-DD]` | Download new activities from Garmin and import the new rides |
| `ride.py import [folder or .fit ...]` | Import .fit files (default: iCloud Drive › Rides) |
| `ride.py import-peloton CSV` | Add classes from Peloton's workouts CSV export |
| `ride.py sync-peloton` | Download second-by-second data for Peloton classes |
| `ride.py rebuild` | Make the database again from iCloud Drive › Rides |
| `ride.py rebuild-segments` | Recompute segments and efforts from the database |

## Database

| Table | Contents |
|---|---|
| `activities` | One row per ride: source, indoor flag, Zwift world, title, totals, power/HR/cadence averages, NP, bounding box, plus `extra` JSON with every other FIT session field |
| `records` | Every recorded sample: time, position, altitude, distance, speed, power, cadence, HR, temperature, L/R balance, `extra` JSON. Stored as scaled integers to keep the file small; query `records_v` for plain units |
| `laps`, `devices` | Laps and recording devices/sensors, each with `extra` JSON |
| `power_bests` | Best average power per ride for 1 s … 60 min |
| `segments`, `segment_efforts` | Segments and every time a ride went through one, ranked |
| `files` | Every .fit file seen, by SHA-256, and what became of it |

Missing data is NULL (Zwift's "0 bpm" heart rate is stored as NULL).

## How segments are found

Computed at import (and by `ride.py rebuild-segments`), in `segments.py`:

* **Climbs**: sections with at least 30 m of gain, 400 m length and 3% average grade, and long
  gentle climbs gaining 50 m or more at 1.5% or more, allowing short dips on the way up.
* **Kicks**: short steep pitches (200 m–1.2 km, 6%+ average, 15 m+ gain) are climbs too, so a long
  climb gets one segment for the whole climb plus one per steep section.
* **Sprints**: the fastest flat 400 m of a ride, if clearly above the ride's average speed.
* **Descents**: the same search as climbs, downhill. Every segment is labelled by what the road
  actually does (climb, descent, flat or sprint).
* A climb, descent or sprint becomes a segment once you've ridden it twice. Big climbs (100 m+
  gain, or 50 m+ at 6%+) count after one ride. Zwift worlds are handled the same way in their
  virtual coordinates.
* **Names** come from OpenStreetMap (road and town at each end, looked up once and cached);
  Zwift segments are named after the route you usually ride them on.
* **Overlaps**: one segment per stretch of road. A segment is dropped if it is the same stretch
  as one already kept or a piece of a longer climb (unless it is a kick clearly steeper than the
  climb), and a longer climb only stands in for a shorter one if you rode the longer one too.
* **Named segments** live in `segments.json`: Zwift's own KOM climbs and sprints (from the
  MIT-licensed [zwift-data](https://github.com/andipaetzold/zwift-data) package) and the Alpe du
  Zwift bends. An auto segment within 150 m of a named one is replaced by it.
* **Your own named segments** (real roads) go in `my-segments.json` in iCloud Drive › Rides,
  same format, so no real places end up in the repo. `"via": [lat, lon]` forces the route through
  a point; `{"hide": true, "start": …, "end": …}` removes an auto segment. Each segment page shows
  the snippet to name it.
* **Climb Portal climbs** come from ride titles ("Climb Portal: Mt Fuji at 100% Elevation"): bottom
  of the climb to its highest point, a segment even if ridden once.
