#!/usr/bin/env python3
"""Rides: your rides in one SQLite database, with a web app to look at them.

Commands:
  ride.py open                          sync from Garmin, open the app in your browser; stops when you close it
  ride.py serve                         the server behind the Rides window app (stops with it)
  ride.py sync [--since YYYY-MM-DD]     download new rides from Garmin's Personal API, then import
  ride.py import [FOLDER_OR_FILE ...]   add .fit files (skips files already imported, by SHA-256)
  ride.py import-peloton CSV            add classes from Peloton's workouts CSV export
  ride.py rebuild                       make the database again from iCloud Drive › Rides
  ride.py rebuild-segments              recompute segments and efforts from the database only

Everything the database is made from (original .fit files, Peloton data, ride titles, your own
segments, planned routes) lives in iCloud Drive › Rides (or RIDES_SYNC_DIR). The database itself
is rebuildable, so it stays on this Mac in ~/Library/Application Support/Rides. Nothing is stored
in this code folder.
"""
import argparse
import datetime as dt
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
from pathlib import Path

import fitdecode

import segments

ROOT = Path(__file__).resolve().parent
from paths import APP_DIR, FIT_DIR, PELOTON_DIR, ROUTES_DIR, SYNC_DIR, write_atomic
DB_PATH = APP_DIR / "rides.sqlite"
TITLES = SYNC_DIR / "titles.json"   # ride titles (not stored in .fit files), by file name or sha256
PORT = int(os.environ.get("RIDES_PORT", 8765))

SEMI = 180.0 / 2**31
POWER_DURATIONS = [1, 5, 10, 15, 30, 60, 120, 300, 600, 1200, 1800, 3600]

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
  sha256 TEXT PRIMARY KEY,
  path TEXT NOT NULL,
  size_bytes INTEGER,
  imported_at TEXT NOT NULL,
  status TEXT NOT NULL,            -- imported | duplicate | skipped | error
  activity_id INTEGER,             -- the activity this file became (or duplicates)
  note TEXT
);
CREATE TABLE IF NOT EXISTS activities (
  id INTEGER PRIMARY KEY,
  file_sha256 TEXT NOT NULL REFERENCES files(sha256),
  source TEXT NOT NULL,            -- zwift | garmin | peloton (where the recording came from)
  category TEXT,                   -- zwift | outdoor | peloton | indoor (what the app filters on)
  indoor INTEGER NOT NULL,         -- 1 for virtual/indoor rides
  world TEXT,                      -- outdoor, or the Zwift world (watopia, london, ...)
  title TEXT,
  sport TEXT, sub_sport TEXT,
  start_time TEXT NOT NULL,        -- UTC, ISO 8601
  start_ts INTEGER NOT NULL,       -- unix seconds
  elapsed_s REAL, moving_s REAL, distance_m REAL,
  ascent_m REAL, descent_m REAL,
  avg_speed REAL, max_speed REAL,  -- m/s
  avg_power REAL, max_power REAL, np REAL, work_kj REAL,
  avg_hr REAL, max_hr REAL,
  avg_cadence REAL, max_cadence REAL,
  calories REAL, avg_temp REAL,
  start_lat REAL, start_lon REAL,
  min_lat REAL, min_lon REAL, max_lat REAL, max_lon REAL,
  device_manufacturer TEXT, device_product TEXT,
  has_gps INTEGER, has_power INTEGER, has_hr INTEGER,
  extra TEXT                       -- JSON: every other session/file_id field
);
CREATE INDEX IF NOT EXISTS activities_start ON activities(start_ts);
CREATE TABLE IF NOT EXISTS records (
  -- Stored as scaled integers to keep the file small enough for the browser;
  -- the records_v view gives the same data in plain units.
  activity_id INTEGER NOT NULL,
  t INTEGER NOT NULL,              -- seconds since the activity start
  lat_e6 INTEGER, lon_e6 INTEGER,  -- degrees x 1e6
  alt_dm INTEGER,                  -- altitude, decimetres
  dist_m INTEGER,                  -- distance from start, metres
  speed_cms INTEGER,               -- speed, cm/s
  power INTEGER, cadence INTEGER, hr INTEGER,
  temp INTEGER,                    -- deg C
  lr_balance INTEGER,              -- right leg %, when the meter reports it
  extra TEXT,                      -- JSON: other non-empty record fields
  PRIMARY KEY (activity_id, t)
) WITHOUT ROWID;
CREATE VIEW IF NOT EXISTS records_v AS
  SELECT activity_id, t, lat_e6/1e6 AS lat, lon_e6/1e6 AS lon, alt_dm/10.0 AS alt, dist_m AS dist,
         speed_cms/100.0 AS speed, power, cadence, hr, temp, lr_balance, extra FROM records;
CREATE TABLE IF NOT EXISTS laps (
  activity_id INTEGER NOT NULL,
  idx INTEGER NOT NULL,
  start_time TEXT, elapsed_s REAL, timer_s REAL, distance_m REAL,
  avg_power REAL, max_power REAL, avg_hr REAL, max_hr REAL,
  avg_cadence REAL, avg_speed REAL, ascent_m REAL, trigger TEXT,
  extra TEXT,
  PRIMARY KEY (activity_id, idx)
);
CREATE TABLE IF NOT EXISTS devices (
  activity_id INTEGER NOT NULL,
  idx INTEGER NOT NULL,
  device_index TEXT, manufacturer TEXT, product TEXT, serial_number TEXT,
  software_version TEXT, device_type TEXT, source_type TEXT, battery_status TEXT,
  extra TEXT,
  PRIMARY KEY (activity_id, idx)
);
CREATE TABLE IF NOT EXISTS power_bests (
  activity_id INTEGER NOT NULL,
  duration_s INTEGER NOT NULL,
  watts REAL NOT NULL,
  PRIMARY KEY (activity_id, duration_s)
);
"""


# ---------------------------------------------------------------- helpers

def jsonable(v):
    if isinstance(v, (dt.datetime, dt.date, dt.time)):
        return v.isoformat()
    if isinstance(v, tuple):
        v = [jsonable(x) for x in v]
        return None if all(x is None for x in v) else v
    if isinstance(v, bytes):
        return v.hex()
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return None
    return v


def fields_of(msg):
    out = {}
    for f in msg.fields:
        if f.name.startswith("unknown_"):
            continue
        v = jsonable(f.value)
        if v is not None:
            out[f.name] = v
    return out


def pick(d, *names):
    for n in names:
        v = d.get(n)
        if v is not None:
            return v
    return None


def nz(v):
    """Zero means 'no sensor' for HR and similar fields in Zwift files."""
    return None if v in (0, None) else v


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def to_ts(v):
    if isinstance(v, str):
        v = dt.datetime.fromisoformat(v)
    if v.tzinfo is None:
        v = v.replace(tzinfo=dt.timezone.utc)
    return int(v.timestamp())


ZWIFT_WORLDS = {  # approximate centre of each Zwift map's virtual coordinates
    "watopia": (-11.64, 166.95), "makuri-islands": (-10.75, 165.84),
    "france": (-21.69, 166.19), "london": (51.50, -0.11), "new-york": (40.78, -73.96),
    "richmond": (37.54, -77.43), "innsbruck": (47.27, 11.40), "yorkshire": (53.99, -1.55),
    "paris": (48.86, 2.30), "scotland": (55.63, -5.23), "bologna": (44.49, 11.33),
    "crit-city": (-10.38, 165.80),
}


def zwift_world(lat, lon, title):
    t = (title or "").lower()
    for w in ZWIFT_WORLDS:
        if " in " + w.replace("-", " ") in t:
            return w
    if lat is None:
        return "zwift"
    best = min(ZWIFT_WORLDS, key=lambda w: segments.dist_m(lat, lon, *ZWIFT_WORLDS[w]))
    return best if segments.dist_m(lat, lon, *ZWIFT_WORLDS[best]) < 60_000 else "zwift"


def load_titles():
    return json.loads(TITLES.read_text()) if TITLES.exists() else {}


def save_titles(new):
    titles = load_titles()
    titles.update(new)
    write_atomic(TITLES, json.dumps(titles, indent=1, sort_keys=True))


# ---------------------------------------------------------------- parsing

def parse_fit(data):
    """The messages Rides uses from a .fit file's bytes."""
    msgs = {"file_id": [], "session": [], "lap": [], "record": [], "device_info": []}
    with fitdecode.FitReader(data, check_crc=fitdecode.CrcCheck.WARN,
                             error_handling=fitdecode.ErrorHandling.WARN) as r:
        for frame in r:
            if isinstance(frame, fitdecode.FitDataMessage) and frame.name in msgs:
                msgs[frame.name].append(fields_of(frame))
    return msgs


def resample_1s(times, values, max_gap=5):
    """1-second series; gaps up to max_gap s are held, longer gaps count as 0 (stopped)."""
    if not times:
        return []
    t0 = times[0]
    out = [0.0] * (times[-1] - t0 + 1)
    for i, (t, v) in enumerate(zip(times, values)):
        nxt = times[i + 1] if i + 1 < len(times) else t + 1
        hold = min(nxt - t, max_gap)
        for k in range(t - t0, t - t0 + hold):
            out[k] = v
    return out


def best_averages(series, durations):
    n = len(series)
    if n == 0:
        return {}
    pref = [0.0]
    for v in series:
        pref.append(pref[-1] + v)
    res = {}
    for d in durations:
        if d > n:
            break
        res[d] = max(pref[i + d] - pref[i] for i in range(n - d + 1)) / d
    return res


def normalized_power(p1s):
    if len(p1s) < 30:
        return None
    pref = [0.0]
    for v in p1s:
        pref.append(pref[-1] + v)
    rolled = [(pref[i + 30] - pref[i]) / 30 for i in range(len(p1s) - 29)]
    return (sum(x ** 4 for x in rolled) / len(rolled)) ** 0.25


RECORD_CORE = {"timestamp", "position_lat", "position_long", "altitude", "enhanced_altitude",
               "distance", "speed", "enhanced_speed", "power", "cadence", "heart_rate",
               "temperature", "left_right_balance"}


def build_activity(msgs, title_hint):
    fid = msgs["file_id"][0] if msgs["file_id"] else {}
    ses = msgs["session"][0] if msgs["session"] else {}
    recs = [r for r in msgs["record"] if r.get("timestamp")]
    if not recs:
        raise ValueError("no records")
    manufacturer = str(fid.get("manufacturer") or "")
    product = str(pick(fid, "garmin_product", "product_name", "product") or "")
    source = "zwift" if manufacturer == "zwift" else "garmin"
    sub_sport = ses.get("sub_sport")
    indoor = int(source == "zwift" or sub_sport in ("virtual_activity", "indoor_cycling"))

    start_ts = to_ts(ses.get("start_time") or recs[0]["timestamp"])
    rows, seen = [], set()
    for r in recs:
        t = to_ts(r["timestamp"]) - start_ts
        if t in seen or t < 0:
            continue
        seen.add(t)
        lat, lon = r.get("position_lat"), r.get("position_long")
        lat = lat * SEMI if lat not in (None, 0) else None
        lon = lon * SEMI if lon not in (None, 0) and lat is not None else None
        if lon is None:
            lat = None
        lrb = r.get("left_right_balance")
        if isinstance(lrb, int):
            lrb = (lrb & 0x7F) if lrb & 0x80 else None
        extra = {k: v for k, v in r.items() if k not in RECORD_CORE and v not in (0, 0.0, "", [])}
        rows.append(dict(
            t=t, lat=lat, lon=lon,
            alt=pick(r, "enhanced_altitude", "altitude"),
            dist=r.get("distance"),
            speed=pick(r, "enhanced_speed", "speed"),
            power=r.get("power"), cadence=r.get("cadence"),
            hr=nz(r.get("heart_rate")), temp=r.get("temperature"),
            lr_balance=lrb if isinstance(lrb, (int, float)) else None,
            extra=json.dumps(extra, separators=(",", ":")) if extra else None,
        ))
    rows.sort(key=lambda x: x["t"])

    has_power = any(x["power"] for x in rows)
    has_hr = any(x["hr"] for x in rows)
    gps = [(x["lat"], x["lon"]) for x in rows if x["lat"] is not None]

    p_times = [x["t"] for x in rows if x["power"] is not None]
    p_vals = [x["power"] for x in rows if x["power"] is not None]
    p1s = resample_1s(p_times, p_vals) if has_power else []
    bests = best_averages(p1s, POWER_DURATIONS) if p1s else {}

    world = "outdoor"
    if indoor:
        world = zwift_world(gps[0][0] if gps else None, gps[0][1] if gps else None, title_hint)

    def avg(key):
        vals = [x[key] for x in rows if x[key] is not None]
        return sum(vals) / len(vals) if vals else None

    def mx(key):
        vals = [x[key] for x in rows if x[key] is not None]
        return max(vals) if vals else None

    core_ses = {"start_time", "total_elapsed_time", "total_timer_time", "total_distance",
                "total_ascent", "total_descent", "avg_speed", "enhanced_avg_speed", "max_speed",
                "enhanced_max_speed", "avg_power", "max_power", "normalized_power",
                "avg_heart_rate", "max_heart_rate", "avg_cadence", "max_cadence",
                "total_calories", "sport", "sub_sport", "start_position_lat", "start_position_long"}
    extra = {"session": {k: v for k, v in ses.items() if k not in core_ses}, "file_id": fid}

    act = dict(
        source=source, indoor=indoor, world=world,
        category="zwift" if source == "zwift" else "indoor" if indoor else "outdoor",
        title=title_hint or default_title(start_ts, indoor, world),
        sport=ses.get("sport"), sub_sport=sub_sport,
        start_time=dt.datetime.fromtimestamp(start_ts, dt.timezone.utc).isoformat().replace("+00:00", "Z"),
        start_ts=start_ts,
        elapsed_s=pick(ses, "total_elapsed_time") or (rows[-1]["t"] if rows else None),
        moving_s=ses.get("total_timer_time"),
        distance_m=pick(ses, "total_distance") or mx("dist"),
        ascent_m=ses.get("total_ascent"), descent_m=ses.get("total_descent"),
        avg_speed=pick(ses, "enhanced_avg_speed", "avg_speed"),
        max_speed=pick(ses, "enhanced_max_speed", "max_speed") or mx("speed"),
        avg_power=(sum(p1s) / len(p1s)) if p1s else None,
        max_power=mx("power") if has_power else None,
        np=normalized_power(p1s) if p1s else None,
        work_kj=(sum(p1s) / 1000) if p1s else None,
        avg_hr=nz(ses.get("avg_heart_rate")) or avg("hr"), max_hr=nz(ses.get("max_heart_rate")) or mx("hr"),
        avg_cadence=ses.get("avg_cadence"), max_cadence=ses.get("max_cadence"),
        calories=nz(ses.get("total_calories")), avg_temp=avg("temp"),
        start_lat=gps[0][0] if gps else None, start_lon=gps[0][1] if gps else None,
        min_lat=min(g[0] for g in gps) if gps else None, max_lat=max(g[0] for g in gps) if gps else None,
        min_lon=min(g[1] for g in gps) if gps else None, max_lon=max(g[1] for g in gps) if gps else None,
        device_manufacturer=manufacturer, device_product=product,
        has_gps=int(bool(gps)), has_power=int(has_power), has_hr=int(has_hr),
        extra=json.dumps(extra, separators=(",", ":")),
    )
    return act, rows, bests


def default_title(start_ts, indoor, world):
    if indoor:
        return f"Zwift ride in {world.replace('-', ' ').title()}" if world != "zwift" else "Zwift ride"
    hour = dt.datetime.fromtimestamp(start_ts).hour
    part = "Morning" if hour < 12 else "Afternoon" if hour < 17 else "Evening" if hour < 21 else "Night"
    return f"{part} ride"


# ---------------------------------------------------------------- grey map tiles

# The outdoor maps are OpenStreetMap in grey. Each tile is fetched once, turned grey here and kept
# in App Support, so maps load from disk and the browser just shows plain pictures (greying them
# in the page made zooming slow and the map flash).
TILES_DIR = APP_DIR / "tiles"
TILE_DAYS = 90   # tiles older than this are dropped (and fetched fresh if you look there again)


def tidy_tiles():
    import time
    old = time.time() - TILE_DAYS * 86400
    for f in TILES_DIR.glob("*/*/*.png"):
        if f.stat().st_mtime < old:
            f.unlink(missing_ok=True)
_tile_locks = {}


_osm = None


def _osm_get(path):
    """A tile from tile.openstreetmap.org over a kept-open connection per thread (a new secure
    connection for every tile was most of the wait)."""
    import http.client
    import threading
    global _osm
    if _osm is None:
        _osm = threading.local()
    for attempt in range(2):
        conn = getattr(_osm, "conn", None) or http.client.HTTPSConnection("tile.openstreetmap.org", timeout=20)
        _osm.conn = conn
        try:
            conn.request("GET", path, headers={"User-Agent": "Rides/1.0 (personal ride log; tiles cached on disk)"})
            r = conn.getresponse()
            data = r.read()
            if r.status != 200:
                raise OSError(f"tile server said {r.status}")
            return data
        except (http.client.HTTPException, ConnectionError, TimeoutError):
            conn.close()
            _osm.conn = None
            if attempt:
                raise


def grey_tile(z, x, y):
    """PNG bytes of OpenStreetMap tile z/x/y, in grey."""
    import io
    import threading
    path = TILES_DIR / str(z) / str(x) / f"{y}.png"
    if path.exists():
        return path.read_bytes()
    lock = _tile_locks.setdefault((z, x, y), threading.Lock())
    with lock:
        if path.exists():
            return path.read_bytes()
        from PIL import Image
        img = Image.open(io.BytesIO(_osm_get(f"/{z}/{x}/{y}.png"))).convert("L")
        img = img.point(lambda g: max(0, min(255, round(128 + (g - 128) * 0.85 + 12))))   # softer, a touch lighter
        out = io.BytesIO()
        img.save(out, "PNG", optimize=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(out.getvalue())
        tmp.replace(path)
        _tile_locks.pop((z, x, y), None)
        return out.getvalue()


# ---------------------------------------------------------------- planned routes

# Routes made on the Plan page: one .gpx per route in iCloud Drive › Rides › Routes (ready
# to import into Garmin Connect as a course). The planner's own points and
# settings ride along inside the file, so a route opens back up for editing.


def route_path(name):
    name = re.sub(r"[/\\:\x00-\x1f]", "-", (name or "").strip())[:80].strip(". ")
    if not name:
        raise ValueError("Give the route a name.")
    return ROUTES_DIR / f"{name}.gpx"


def list_routes():
    if not ROUTES_DIR.exists():
        return []
    out = []
    for p in sorted(ROUTES_DIR.glob("*.gpx"), key=lambda p: -p.stat().st_mtime):
        m = re.search(r"<(?:rides|ridelog):distance>([\d.]+)<", p.read_text(errors="ignore"))
        out.append({"name": p.stem, "distance_m": float(m[1]) if m else None, "modified": p.stat().st_mtime})
    return out


# ---------------------------------------------------------------- Climb Portal rides

# Zwift doesn't always pass a Climb Portal ride's name on to Garmin: some arrive as just
# "Virtual Cycling". Those are named from the climb itself. Every portal climb is the real climb's
# elevation profile, so the ride's climb is matched, shape and height, against each climb on Zwift
# Insider's list of portal climbs, using the profile of the climb's segment (from the
# VeloViewer chart on its Zwift Insider page). The list is cached with your data and fetched again
# when a ride's climb isn't on it.
PORTAL_LIST = APP_DIR / "portal-climbs.json"
PORTAL_LIST_URL = "https://zwiftinsider.com/climb-portal-list/"
GENERIC_ZWIFT_TITLES = re.compile(r"^(Virtual (Cycling|Ride)|Zwift ride( in .*)?|Climb Portal ride( in .*)?)$", re.I)


def _get(url):
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    return urllib.request.urlopen(req, timeout=20).read().decode("utf-8", "ignore")


def _unpolyline(enc):
    """VeloViewer's arrays: Google-polyline-style deltas, one number at a time."""
    out, v, i = [], 0, 0
    while i < len(enc):
        shift = r = 0
        while True:
            b = ord(enc[i]) - 63
            i += 1
            r |= (b & 0x1F) << shift
            shift += 5
            if b < 0x20:
                break
        v += ~(r >> 1) if r & 1 else r >> 1
        out.append(v)
    return out


def _segment_profile(seg_id):
    """[[metres, metres up], ...] every ~100 m along a segment, from its VeloViewer chart."""
    page = _get(f"https://veloviewer.com/segments/{seg_id}/embed")
    e, d = (re.search(k + r'":"(.*?)"', page) for k in ("elevationArr", "distanceArr"))
    if not (e and d):
        return None
    e, d = (_unpolyline(json.loads(f'"{m[1]}"')) for m in (e, d))   # decimetres
    prof, last = [], -1e9
    for di, ei in zip(d, e):
        if di / 10 - last >= 100 or di == d[-1]:
            prof.append([round(di / 10), round((ei - e[0]) / 10, 1)])
            last = di / 10
    return prof


def portal_list(refresh=False):
    """[{"name", "km", "m", "profile"}] of every Climb Portal climb."""
    import html
    import time
    cached = json.loads(PORTAL_LIST.read_text()) if PORTAL_LIST.exists() else []
    if cached and (not refresh or time.time() - PORTAL_LIST.stat().st_mtime < 86400):   # at most daily
        return cached
    try:
        page = _get(PORTAL_LIST_URL)
    except OSError as e:
        print(f"portal climbs: couldn't fetch the list ({e})", file=sys.stderr)
        return cached
    have = {c["name"]: c for c in cached if c.get("profile")}
    climbs = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S):
        cells = [html.unescape(re.sub(r"<[^>]+>", "", c)).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
        link = re.search(r'href="(https://zwiftinsider\.com/portal/[^"]+)"', row)
        km = len(cells) >= 3 and re.match(r"([\d.]+)\s*km", cells[1])
        m = len(cells) >= 3 and re.match(r"([\d,]+)\s*m", cells[2])
        if not (km and m):
            continue
        c = dict(name=cells[0], km=float(km[1]), m=float(m[1].replace(",", "")), profile=None)
        if c["name"] in have:
            c["profile"] = have[c["name"]]["profile"]
        elif link:
            try:   # the climb's own segment: the one whose length is closest to the climb's
                ids = dict.fromkeys(re.findall(r"veloviewer\.com/segments/(\d+)/embed", _get(link[1])))
                profs = [p for p in map(_segment_profile, ids) if p]
                if profs:
                    c["profile"] = min(profs, key=lambda p: abs(p[-1][0] / 1000 - c["km"]))
            except OSError as e:
                print(f"portal climbs: no profile for {c['name']} ({e})", file=sys.stderr)
        climbs.append(c)
    if climbs:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        PORTAL_LIST.write_text(json.dumps(climbs, ensure_ascii=False))
    return climbs or cached


def climb_profile(dist, alt):
    """The ride's climb, from its lowest point up to its highest point: (metres below the top at
    each record, height relative to the top, height gained), counted from the top down. None if
    there's no climb."""
    import numpy as np
    pts = [(d, a) for d, a in zip(dist, alt) if d is not None and a is not None]
    if len(pts) < 50:
        return None
    d, a = np.array([p[0] for p in pts]), np.array([p[1] for p in pts])
    i1 = int(np.argmax(a))
    i0 = int(np.argmin(a[:i1 + 1]))
    if a[i1] - a[i0] < 50:
        return None
    return (d[i1] - d[i0:i1 + 1])[::-1], (a[i0:i1 + 1] - a[i1])[::-1], float(a[i1] - a[i0])


def profile_gap(p, q):
    """How different two climbs' shapes are: RMS height gap over the top part both share, with q
    scaled to p's height, as a share of p's height. About 0.01 for the same climb."""
    import numpy as np
    (x1, y1, g1), (x2, y2, g2) = p, q
    grid = np.arange(0, 0.95 * min(x1.max(), x2.max()), 100)
    if len(grid) < 5:
        return 1.0
    return float(np.sqrt(np.mean((np.interp(grid, x1, y1) - np.interp(grid, x2, y2) * g1 / g2) ** 2)) / g1)


def match_portal(prof, climbs):
    """(climb name, elevation %) for the Climb Portal climb a ride went up, else None: the climb
    whose shape is closest, if it's close (gap under 0.05; the same climb is usually under 0.01)
    and no other climb on the list comes near it."""
    import numpy as np
    below, _, gain = prof
    fits = []
    for c in climbs:
        if not c.get("profile"):
            continue
        x = np.array([p[0] for p in c["profile"]], float)
        y = np.array([p[1] for p in c["profile"]], float)
        top = int(np.argmax(y))
        ref = ((x[top] - x[:top + 1])[::-1], (y[:top + 1] - y[top])[::-1], float(y[top] - y[:top + 1].min()))
        km_ride, km_ref = below.max() / 1000, ref[0].max() / 1000
        if not 0.95 * km_ref <= km_ride <= km_ref + 1.5:   # plus the road from the portal to the foot
            continue
        fits.append((profile_gap(prof, ref), c["name"], 25 * round(4 * gain / ref[2])))   # height: 25% steps
    fits.sort()
    if not fits or fits[0][0] > 0.05 or fits[0][2] <= 0 or (len(fits) > 1 and fits[1][0] < 2 * fits[0][0]):
        return None
    return fits[0][1], fits[0][2]


def portal_title(name, pct, world):
    import unicodedata
    name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()   # as Zwift writes it
    return f"Climb Portal: {name} at {pct}% Elevation in {world.replace('-', ' ').title()}"


def name_portal_rides(con):
    """Give Zwift rides that came in with a generic title their Climb Portal name. Returns how many."""
    # Every portal ride starts at the world's portal: where your named portal rides started.
    portals = con.execute("SELECT DISTINCT world, round(start_lat, 3), round(start_lon, 3) FROM activities "
                          "WHERE title LIKE 'Climb Portal:%' AND start_lat IS NOT NULL").fetchall()
    rides = [(aid, title, world) for aid, title, world, lat, lon in con.execute(
        "SELECT id, title, world, start_lat, start_lon FROM activities WHERE source = 'zwift' AND start_lat IS NOT NULL")
        if GENERIC_ZWIFT_TITLES.match(title or "")
        and any(w == world and segments.dist_m(lat, lon, plat, plon) < 400 for w, plat, plon in portals)]
    if not rides:
        return 0
    def profile(aid):
        rec = con.execute("SELECT dist, alt FROM records_v WHERE activity_id = ? ORDER BY t", (aid,)).fetchall()
        return climb_profile([r[0] for r in rec], [r[1] for r in rec])
    named, new_titles = 0, {}

    def retitle(aid, t):
        con.execute("UPDATE activities SET title = ? WHERE id = ?", (t, aid))
        for (path,) in con.execute("SELECT path FROM files WHERE activity_id = ? AND status = 'imported'", (aid,)):
            new_titles[Path(path).name] = t
    for refresh in (False, True):    # a climb not on the cached list: fetch the list again, once
        climbs = portal_list(refresh)
        left = []
        for aid, title, world in rides:
            prof = profile(aid)
            m = prof and match_portal(prof, climbs)
            if not m:
                left.append((aid, title, world))
                continue
            t = portal_title(*m, world)
            if t == title:
                continue
            retitle(aid, t)
            print(f"named ride {aid}: {t}")
            named += 1
        rides = left
        if not rides:
            break
    for aid, title, world in rides:   # started at the portal, but its climb isn't one we can name
        rec = con.execute("SELECT dist, alt FROM records_v WHERE activity_id = ? AND dist IS NOT NULL "
                          "AND alt IS NOT NULL ORDER BY t", (aid,)).fetchall()
        top = max(range(len(rec)), key=lambda i: rec[i][1]) if rec else 0
        foot = min(range(top + 1), key=lambda i: rec[i][1]) if rec else 0
        if not rec or rec[top][1] - rec[foot][1] < 100 or rec[foot][0] > 1500:
            continue    # no big climb straight from the portal: some other ride
        t = f"Climb Portal ride in {world.replace('-', ' ').title()}"
        if t != title:
            retitle(aid, t)
    con.commit()
    if new_titles:
        save_titles(new_titles)    # so a re-import keeps the name
    return named


# ---------------------------------------------------------------- import

PLACES = APP_DIR / "places.json"   # cached road/town names for segment endpoints


_place_cache = {}


def find_place(q, lat=None, lon=None):
    """Towns, villages and areas matching what's typed so far, from OpenStreetMap data via Photon
    (made for search-as-you-type), nearest to (lat, lon) first. Returns {"places": [{label, lat, lon}]}."""
    import urllib.parse
    import urllib.request
    q = q.strip()
    if len(q) < 2:
        return {"places": []}
    key = (q.lower(), lat, lon)
    if key in _place_cache:
        return _place_cache[key]
    params = [("q", q), ("limit", 12)] + [("layer", l) for l in ("city", "district", "locality", "county", "street")]
    if lat and lon:
        params += [("lat", lat), ("lon", lon)]
    req = urllib.request.Request("https://photon.komoot.io/api/?" + urllib.parse.urlencode(params),
                                 headers={"User-Agent": "Rides/1.0 (personal ride log)"})
    with urllib.request.urlopen(req, timeout=15) as r:
        feats = json.loads(r.read()).get("features", [])
    out, seen = [], set()
    for f in feats:
        p = f["properties"]
        where = [x for x in (p.get("city") if p.get("city") != p.get("name") else None, p.get("state"),
                             p.get("country") if p.get("countrycode") != "US" else None) if x]
        label = ", ".join([p.get("name", "")] + where)
        if label in seen:
            continue
        seen.add(label)
        lo, la = f["geometry"]["coordinates"]
        place = {"label": label, "lat": la, "lon": lo}
        if p.get("type") == "street":   # a road: get_road() fetches its shape when ticked
            place.update(kind="road", name=p.get("name"), city=p.get("city") or "", state=p.get("state") or "")
        out.append(place)
    _place_cache[key] = {"places": out}
    return _place_cache[key]


ROADS = APP_DIR / "roads.json"   # road shapes already looked up


def get_road(name, city="", state=""):
    """Points every ~100 m along the OpenStreetMap road `name` in `city`, from Nominatim (each piece
    of the road is its own OSM way, so ask for all of them). Returns {"points": [[lat, lon], ...]}."""
    import urllib.parse
    import urllib.request
    key = f"{name}|{city}|{state}"
    cache = json.loads(ROADS.read_text()) if ROADS.exists() else {}
    if key in cache:
        return {"points": cache[key]}
    params = {"street": name, "city": city, "state": state, "format": "jsonv2", "limit": 50,
              "dedupe": 0, "polygon_geojson": 1, "polygon_threshold": 0.00005}
    req = urllib.request.Request("https://nominatim.openstreetmap.org/search?" + urllib.parse.urlencode(
        {k: v for k, v in params.items() if v != ""}), headers={"User-Agent": "Rides/1.0 (personal ride log)"})
    with urllib.request.urlopen(req, timeout=20) as r:
        found = json.loads(r.read())
    lines = []
    for f in found:
        g = f.get("geojson", {})
        if f.get("category") != "highway":
            continue
        lines += [g["coordinates"]] if g.get("type") == "LineString" else g.get("coordinates", []) if g.get("type") == "MultiLineString" else []
    pts = []
    for line in lines:
        g = [(la, lo) for lo, la in line]
        for (a, b), (c, d) in zip(g, g[1:]):
            m = math.hypot((c - a) * 111000, (d - b) * 111000 * math.cos(math.radians(a)))
            k = max(1, int(m // 100))
            pts += [[round(a + (c - a) * i / k, 5), round(b + (d - b) * i / k, 5)] for i in range(k)]
        if g:
            pts.append([round(g[-1][0], 5), round(g[-1][1], 5)])
    if pts:
        cache[key] = pts
        APP_DIR.mkdir(parents=True, exist_ok=True)
        ROADS.write_text(json.dumps(cache))
    return {"points": pts}


ZWIFT_MAPS = ROOT / "web" / "zwift-maps"   # not in git: downloaded on first use


def zwift_map(slug):
    """The map image zwiftmap.com draws for a Zwift world (github.com/andipaetzold/zwiftmap), cached."""
    import urllib.request
    path = ZWIFT_MAPS / f"{slug}.png"
    if not path.exists():
        url = f"https://raw.githubusercontent.com/andipaetzold/zwiftmap/main/frontend/src/maps/{slug}.png"
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Rides/1.0"}), timeout=60) as r:
            data = r.read()
        ZWIFT_MAPS.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        shrink_map(path)
    return path


def shrink_map(path, max_pixels=12_000_000):
    """Some world maps are 50 million pixels (Watopia is 8192 x 6144). Redrawing one that big under
    the hover dot made the charts lag, so keep at most about 12 million pixels."""
    import subprocess
    out = subprocess.run(["sips", "-g", "pixelWidth", "-g", "pixelHeight", str(path)], capture_output=True, text=True).stdout
    w, h = (int(x) for x in re.findall(r"pixel(?:Width|Height): (\d+)", out))
    if w * h > max_pixels:
        scale = (max_pixels / (w * h)) ** 0.5
        subprocess.run(["sips", "--resampleHeightWidth", str(round(h * scale)), str(round(w * scale)), str(path)], capture_output=True, check=True)


def place_lookup():
    """Road and town names from OpenStreetMap's Nominatim, cached so each point is looked up
    once (Nominatim allows one request per second)."""
    import time
    import urllib.request
    cache = json.loads(PLACES.read_text()) if PLACES.exists() else {}
    state = {"last": 0.0, "dirty": False, "failed": False}

    def lookup(lat, lon):
        key = f"{lat:.4f},{lon:.4f}"
        if key in cache:
            return cache[key]
        if state["failed"]:
            return None
        wait = 1.1 - (time.time() - state["last"])
        if wait > 0:
            time.sleep(wait)
        state["last"] = time.time()
        url = (f"https://nominatim.openstreetmap.org/reverse?format=jsonv2&zoom=17"
               f"&lat={lat:.5f}&lon={lon:.5f}")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Rides/1.0 (personal ride log)"})
            with urllib.request.urlopen(req, timeout=20) as r:
                addr = json.loads(r.read()).get("address", {})
        except Exception as e:
            print(f"place names unavailable ({e}); using plain names")
            state["failed"] = True
            return None
        cache[key] = {"road": addr.get("road"),
                      "town": addr.get("town") or addr.get("village") or addr.get("city")
                      or addr.get("hamlet") or addr.get("suburb")}
        state["dirty"] = True
        if len(cache) % 20 == 0:
            PLACES.write_text(json.dumps(cache))
        return cache[key]

    def save():
        if state["dirty"]:
            APP_DIR.mkdir(parents=True, exist_ok=True)
            PLACES.write_text(json.dumps(cache))
    lookup.save = save
    return lookup


CELL = 0.005   # degrees: about 550 m north-south, 420 m east-west here


def fill_route_cells(con):
    """Which ~500 m grid squares each outdoor ride passes through, so the Rides page can list rides
    that go near a place without scanning every GPS point in the browser."""
    con.execute("CREATE TABLE IF NOT EXISTS route_cells (activity_id INTEGER NOT NULL, la INTEGER NOT NULL, "
                "lo INTEGER NOT NULL, PRIMARY KEY (activity_id, la, lo)) WITHOUT ROWID")
    con.execute("CREATE INDEX IF NOT EXISTS route_cells_ll ON route_cells (la, lo)")   # "rides near a place"
    con.execute("DELETE FROM route_cells WHERE activity_id NOT IN (SELECT id FROM activities)")
    k = CELL * 1e6
    n = con.execute(f"""INSERT OR IGNORE INTO route_cells
        SELECT DISTINCT r.activity_id, CAST(round(r.lat_e6 / {k}) AS INTEGER), CAST(round(r.lon_e6 / {k}) AS INTEGER)
        FROM records r JOIN activities a ON a.id = r.activity_id
        WHERE a.world = 'outdoor' AND r.lat_e6 IS NOT NULL
          AND a.id NOT IN (SELECT DISTINCT activity_id FROM route_cells)""").rowcount
    con.commit()
    return n


def fill_route_lines(con):
    """Each outdoor ride's route with a point about every 100 m, for the lifetime map on Trends
    (the full second-by-second track is too much to draw for every ride at once)."""
    con.execute("CREATE TABLE IF NOT EXISTS route_lines (activity_id INTEGER PRIMARY KEY, line TEXT NOT NULL)")
    con.execute("DELETE FROM route_lines WHERE activity_id NOT IN (SELECT id FROM activities)")
    todo = [r[0] for r in con.execute("SELECT id FROM activities WHERE world = 'outdoor' AND has_gps "
                                      "AND id NOT IN (SELECT activity_id FROM route_lines)")]
    for aid in todo:
        line, last = [], None
        for la, lo, d in con.execute("SELECT lat_e6, lon_e6, dist_m FROM records WHERE activity_id = ? "
                                     "AND lat_e6 IS NOT NULL ORDER BY t", (aid,)):
            b = (d or 0) // 100
            if b != last:
                line.append([round(la / 1e6, 5), round(lo / 1e6, 5)])
                last = b
        if len(line) > 1:
            con.execute("INSERT INTO route_lines VALUES (?, ?)", (aid, json.dumps(line, separators=(",", ":"))))
    con.commit()
    return len(todo)


def rebuild_segments(con):
    fill_route_cells(con)
    fill_route_lines(con)
    lookup = place_lookup()
    try:
        segments.rebuild(con, lookup)
    finally:
        lookup.save()


_rebuild_lock = None
WEB_DB_PATH = APP_DIR / "web.sqlite"
_web_db_lock = None


def web_db():
    """What the app's page loads: the database without the second-by-second records (most of
    its size), remade whenever the database has changed. The page asks for one ride's records
    at a time through /api/q."""
    import threading
    global _web_db_lock
    _web_db_lock = _web_db_lock or threading.Lock()
    with _web_db_lock:
        if not DB_PATH.exists():
            connect().close()   # no rides yet: an empty database
        if WEB_DB_PATH.exists() and WEB_DB_PATH.stat().st_mtime >= DB_PATH.stat().st_mtime:
            return WEB_DB_PATH
        tmp = WEB_DB_PATH.with_suffix(".tmp")
        tmp.unlink(missing_ok=True)
        src = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=120)
        src.execute("ATTACH ? AS w", (str(tmp),))
        schema = src.execute("SELECT type, name, tbl_name, sql FROM main.sqlite_master WHERE sql IS NOT NULL "
                             "AND name NOT LIKE 'sqlite_%'").fetchall()
        with src:   # one transaction: a consistent copy even while a rebuild writes
            for typ, name, tbl, sql in schema:
                if typ == "table" and name != "records":
                    src.execute(re.sub(r"(?i)^CREATE TABLE (IF NOT EXISTS )?", "CREATE TABLE w.", sql, 1))
                    src.execute(f'INSERT INTO w."{name}" SELECT * FROM main."{name}"')
            for typ, name, tbl, sql in schema:
                if typ == "index" and tbl != "records":
                    src.execute(re.sub(r"(?i)^CREATE (UNIQUE )?INDEX (IF NOT EXISTS )?", lambda m: f"CREATE {m[1] or ''}INDEX w.", sql, 1))
        src.close()
        tmp.replace(WEB_DB_PATH)
        return WEB_DB_PATH


def read_query(sql, params):
    """A read-only query on the full database, for the page (one ride's records)."""
    con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=120)
    try:
        cur = con.execute(sql, params)
        return {"cols": [d[0] for d in cur.description or []], "rows": cur.fetchall()}
    finally:
        con.close()


def rebuild_in_background():
    """The full segment rebuild (20-40 s) after a quick import, without holding up the app: new
    segments a ride makes appear the next time the app loads your rides."""
    import threading
    global _rebuild_lock
    _rebuild_lock = _rebuild_lock or threading.Lock()

    def go():
        with _rebuild_lock:
            con = connect()
            try:
                rebuild_segments(con)
            except Exception as e:
                print("segment rebuild failed:", e)
            finally:
                con.close()
    threading.Thread(target=go, daemon=True).start()


def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=120)   # wait out a segment rebuild writing in the background
    con.execute("PRAGMA foreign_keys=OFF")
    con.executescript(SCHEMA)
    cols = {r[1] for r in con.execute("PRAGMA table_info(activities)")}
    if "category" not in cols:
        con.execute("ALTER TABLE activities ADD COLUMN category TEXT")
        con.execute("UPDATE activities SET category = CASE WHEN source='zwift' THEN 'zwift' "
                    "WHEN indoor=1 THEN 'indoor' ELSE 'outdoor' END")
        con.commit()
    segments.ensure_schema(con)
    return con


def rebuild_db():
    """Make the database again from iCloud Drive › Rides alone: every .fit file, then Peloton's
    CSV and saved classes, then segments. Built under a temporary name and swapped in at the end,
    so the app never sees half a database."""
    global DB_PATH
    final = DB_PATH
    tmp = final.with_name("rebuilding.sqlite")
    tmp.unlink(missing_ok=True)
    DB_PATH = tmp
    try:
        import_paths([FIT_DIR])
        if PELOTON_CSV.exists():
            import_peloton(PELOTON_CSV)
        import_peloton_streams(download=False)
        con = connect()
        con.execute("VACUUM")
        con.close()
    finally:
        DB_PATH = final
    os.replace(tmp, final)
    print(f"rebuilt {final}")


# ---------------------------------------------------------------- Peloton

PELOTON_CSV = PELOTON_DIR / "workouts.csv"
ZONES = {"UTC": 0, "GMT": 0, "EST": -5, "EDT": -4, "CST": -6, "CDT": -5, "MST": -7, "MDT": -6,
         "PST": -8, "PDT": -7}


def peloton_title(title, instructor):
    return (title or "Peloton ride") + (f" with {instructor}" if instructor else "")


def peloton_row_ts(row):
    """A CSV row's start, as a Unix time (None if unreadable). The CSV's zone label ignores
    daylight saving; Peloton's API time replaces it once the class's data is downloaded."""
    m = re.match(r"(\d{4}-\d\d-\d\d \d\d:\d\d) \(([+-]\d\d|[A-Z]+)\)", row.get("Workout Timestamp") or "")
    if not m:
        return None
    zone = m.group(2)
    hours = int(zone) if zone[0] in "+-" else ZONES.get(zone, 0)
    start = dt.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M").replace(tzinfo=dt.timezone(dt.timedelta(hours=hours)))
    return int(start.timestamp())


def merge_peloton_csv(csv_path):
    """Add a new Peloton export to the kept CSV: only classes newer than the newest one already
    kept, so earlier corrections (classes you removed, the pre-2026 power fix) stay as they are."""
    import csv
    import io
    new = list(csv.DictReader(open(csv_path, newline="", encoding="utf-8-sig")))
    if not PELOTON_CSV.exists():
        rows, fields = [], list(new[0].keys()) if new else []
    else:
        with open(PELOTON_CSV, newline="", encoding="utf-8-sig") as f:
            r = csv.DictReader(f)
            rows, fields = list(r), r.fieldnames
    newest = max((peloton_row_ts(r) or 0 for r in rows), default=0)
    rows += [r for r in new if (peloton_row_ts(r) or 0) > newest]
    out = io.StringIO()
    w = csv.DictWriter(out, fieldnames=fields, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    write_atomic(PELOTON_CSV, out.getvalue())


def import_peloton(csv_path):
    """Add cycling classes from Peloton's workout CSV export (summary numbers only: Peloton's
    CSV has no second-by-second data). Each class is keyed by its start time, so re-importing
    a newer export only adds new classes."""
    import csv
    csv_path = Path(csv_path).expanduser()
    if csv_path.resolve() != PELOTON_CSV.resolve():
        merge_peloton_csv(csv_path)   # keep the source so the database can be rebuilt
    con = connect()
    counts = {}
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")

    def num(v):
        v = (v or "").replace(",", "").replace("%", "").strip()
        try:
            return float(v)
        except ValueError:
            return None

    for row in csv.DictReader(open(PELOTON_CSV, newline="", encoding="utf-8-sig")):
        if row.get("Fitness Discipline") != "Cycling":
            counts["skipped (not cycling)"] = counts.get("skipped (not cycling)", 0) + 1
            continue
        ts = peloton_row_ts(row)
        if ts is None:
            counts["unreadable time"] = counts.get("unreadable time", 0) + 1
            continue
        key = f"peloton:{ts}"
        if con.execute("SELECT 1 FROM files WHERE sha256=?", (key,)).fetchone():
            counts["known"] = counts.get("known", 0) + 1
            continue
        base = dict(sha256=key, path=str(PELOTON_CSV), imported_at=now)
        dup = con.execute("SELECT id FROM activities WHERE abs(start_ts-?) <= 600 AND source != 'peloton'",
                          (ts,)).fetchone()  # back-to-back classes (warm-up, then ride) are not duplicates
        if dup:
            insert(con, "files", dict(base, status="duplicate", activity_id=dup[0],
                                      note="a ride already starts within 10 minutes of this class"))
            counts["duplicate"] = counts.get("duplicate", 0) + 1
            continue
        minutes = num(row.get("Length (minutes)"))
        mph, miles = num(row.get("Avg. Speed (mph)")), num(row.get("Distance (mi)"))
        if mph and mph > 60:  # a broken class record (e.g. 221 mph): drop the impossible numbers
            mph = miles = None
        title = peloton_title(row.get("Title"), row.get("Instructor Name"))
        insert(con, "files", dict(base, status="imported"))
        aid = insert(con, "activities", dict(
            file_sha256=key, source="peloton", category="peloton", indoor=1, world="peloton",
            title=title, sport="cycling", sub_sport="indoor_cycling",
            start_time=dt.datetime.fromtimestamp(ts, dt.timezone.utc).isoformat().replace("+00:00", "Z"), start_ts=ts,
            elapsed_s=minutes * 60 if minutes else None, moving_s=minutes * 60 if minutes else None,
            distance_m=miles * 1609.344 if miles else None,
            avg_speed=mph * 0.44704 if mph else None, avg_power=num(row.get("Avg. Watts")) or None,
            work_kj=num(row.get("Total Output")) or None, avg_cadence=num(row.get("Avg. Cadence (RPM)")) or None,
            avg_hr=num(row.get("Avg. Heartrate")), calories=num(row.get("Calories Burned")),
            has_gps=0, has_power=int(bool(num(row.get("Avg. Watts")))), has_hr=int(bool(num(row.get("Avg. Heartrate")))),
            device_manufacturer="peloton", extra=json.dumps(row, separators=(",", ":"))))
        con.execute("UPDATE files SET activity_id=? WHERE sha256=?", (aid, key))
        counts["imported"] = counts.get("imported", 0) + 1
    con.commit()
    con.close()
    if counts.get("imported"):   # their second-by-second data may already be here, unmatched until now
        con = connect()
        con.execute("DROP TABLE IF EXISTS peloton_files")
        con.commit()
        con.close()
    print("peloton:", ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    return counts


PELOTON_POWER_FIX = 0.75   # the Peloton read high before 2026 (see README); same fix as the CSV
PELOTON_FIX_UNTIL = dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc).timestamp()


def import_peloton_streams(download=True):
    """Second-by-second data for Peloton classes, from Peloton's API (peloton.py). Classes already
    in Rides (from the CSV) get their records; a class newer than any in Rides is added. An older
    class with no match is one you removed from Rides: it is listed, not added."""
    from concurrent.futures import ThreadPoolExecutor
    import peloton
    if download:
        peloton.download()
    con = connect()
    newest = con.execute("SELECT max(start_ts) FROM activities WHERE source='peloton'").fetchone()[0] or 0
    # Files already looked at aren't opened again: iCloud may have to download them to do that.
    con.execute("CREATE TABLE IF NOT EXISTS peloton_files (name TEXT PRIMARY KEY)")
    done = {r[0] for r in con.execute("SELECT name FROM peloton_files")}
    counts, not_in_rides = {}, []
    paths = sorted(peloton.PELOTON_DIR.glob("*.json"))
    new = [p for p in paths if p.name not in done]
    if len(paths) > len(new):
        counts["known"] = len(paths) - len(new)
    with ThreadPoolExecutor(16) as pool:   # together, as iCloud may have to download them
        texts = list(pool.map(Path.read_text, new))
    for path, text in zip(new, texts):
        con.execute("INSERT INTO peloton_files VALUES (?)", (path.name,))
        w = json.loads(text)
        ts = int(w["start_time"])
        # The CSV has start minutes, and its time-zone label ignores daylight saving (1 h off in
        # summer): match to the minute, or to the minute an hour either way. Peloton's API time wins.
        row = con.execute("SELECT id FROM activities WHERE source='peloton' AND (start_ts BETWEEN ?-59 AND ? "
                          "OR abs(abs(start_ts-?)-3600) <= 59) ORDER BY abs(start_ts-?) LIMIT 1",
                          (ts, ts, ts, ts)).fetchone()
        ride_ = w.get("ride") or {}
        title = peloton_title(ride_.get("title"), (ride_.get("instructor") or {}).get("name"))
        if row:
            aid = row[0]
            if con.execute("SELECT 1 FROM records WHERE activity_id=? LIMIT 1", (aid,)).fetchone():
                counts["known"] = counts.get("known", 0) + 1
                continue
            con.execute("UPDATE activities SET start_ts=?, start_time=? WHERE id=?",
                        (ts, dt.datetime.fromtimestamp(ts, dt.timezone.utc).isoformat().replace("+00:00", "Z"), aid))
        elif ts > newest:
            key = f"peloton:{ts}"
            insert(con, "files", dict(sha256=key, path=str(path), imported_at=dt.datetime.now(dt.timezone.utc)
                                      .isoformat(timespec="seconds"), status="imported"))
            aid = insert(con, "activities", dict(
                file_sha256=key, source="peloton", category="peloton", indoor=1, world="peloton",
                title=title, sport="cycling", sub_sport="indoor_cycling",
                start_time=dt.datetime.fromtimestamp(ts, dt.timezone.utc).isoformat().replace("+00:00", "Z"),
                start_ts=ts, has_gps=0, device_manufacturer="peloton"))
            con.execute("UPDATE files SET activity_id=? WHERE sha256=?", (aid, key))
            counts["new class"] = counts.get("new class", 0) + 1
        else:
            not_in_rides.append((ts, title, peloton.WORKOUT_URL.format(w["id"])))
            continue
        add_peloton_records(con, aid, w, peloton)
        counts["streams added"] = counts.get("streams added", 0) + 1
    con.commit()
    print("peloton streams:", ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "nothing new")
    for ts, title, url in not_in_rides:
        print(f"peloton: not in Rides (deleted?): {dt.datetime.fromtimestamp(ts):%Y-%m-%d %H:%M} {title} {url}")
    con.close()
    return counts, not_in_rides


def add_peloton_records(con, aid, w, peloton):
    secs, m, units = peloton.streams(w)
    fix = PELOTON_POWER_FIX if w["start_time"] < PELOTON_FIX_UNTIL else 1.0
    to_ms = 1.609344 / 3.6 if (units.get("speed") or "mph") == "mph" else 1 / 3.6
    val = lambda slug, i: m[slug][i] if i < len(m.get(slug) or []) else None
    rows, dist, last_t = [], 0.0, 0
    for i, t in enumerate(secs):
        t = int(t)
        spd = val("speed", i)
        spd = spd * to_ms if spd is not None else None
        if spd:
            dist += spd * max(0, t - last_t)
        last_t = t
        pw = val("output", i)
        res = val("resistance", i)
        rows.append(dict(activity_id=aid, t=t, dist_m=int(dist),
                         speed_cms=int(spd * 100) if spd is not None else None,
                         power=round(pw * fix) if pw is not None else None,
                         cadence=val("cadence", i), hr=val("heart_rate", i) or None,
                         extra=json.dumps({"resistance": res}) if res is not None else None))
    seen = set()
    rows = [r for r in rows if not (r["t"] in seen or seen.add(r["t"]))]
    con.executemany("INSERT OR REPLACE INTO records (activity_id, t, dist_m, speed_cms, power, cadence, hr, extra) "
                    "VALUES (:activity_id, :t, :dist_m, :speed_cms, :power, :cadence, :hr, :extra)", rows)
    p = [r["power"] for r in rows if r["power"] is not None]
    p1s = resample_1s([r["t"] for r in rows if r["power"] is not None], p) if p else []
    con.execute("DELETE FROM power_bests WHERE activity_id=?", (aid,))
    con.executemany("INSERT INTO power_bests VALUES (?,?,?)",
                    [(aid, d, x) for d, x in best_averages(p1s, POWER_DURATIONS).items()])
    hr = [r["hr"] for r in rows if r["hr"]]
    cad = [r["cadence"] for r in rows if r["cadence"] is not None]
    spd = [r["speed_cms"] / 100 for r in rows if r["speed_cms"] is not None]
    secs_total = rows[-1]["t"] if rows else None
    a = dict(np=normalized_power(p1s) if p1s else None, max_power=max(p) if p else None,
             max_hr=max(hr) if hr else None, max_cadence=max(cad) if cad else None,
             max_speed=max(spd) if spd else None, has_power=int(bool(p)), has_hr=int(bool(hr)),
             avg_power=sum(p1s) / len(p1s) if p1s else None,
             work_kj=sum(p1s) / 1000 if p1s else None, avg_hr=sum(hr) / len(hr) if hr else None,
             avg_cadence=sum(cad) / len(cad) if cad else None,
             distance_m=dist or None, elapsed_s=secs_total, moving_s=secs_total,
             avg_speed=dist / secs_total if dist and secs_total else None)
    # Keep the CSV's numbers where it had them; fill in what it lacked (NP, maxima) from the stream.
    cur = dict(zip(a, con.execute(f"SELECT {','.join(a)} FROM activities WHERE id=?", (aid,)).fetchone()))
    upd = {k: v for k, v in a.items() if v is not None and (cur[k] is None or k.startswith(("max_", "np", "has_")))}
    if upd:
        con.execute(f"UPDATE activities SET {', '.join(k + '=?' for k in upd)} WHERE id=?", [*upd.values(), aid])


def insert(con, table, row):
    cols = ",".join(row)
    q = ",".join("?" * len(row))
    return con.execute(f"INSERT INTO {table} ({cols}) VALUES ({q})", list(row.values())).lastrowid


def read_ride(path, data, titles, known):
    """Everything import_file needs from one .fit file's bytes, without touching the database, so
    several can be decoded at once."""
    sha = hashlib.sha256(data).hexdigest()
    out = {"sha": sha, "size": len(data)}
    if sha in known:
        return out
    try:
        msgs = parse_fit(data)
        sport = (msgs["session"][0].get("sport") if msgs["session"] else "cycling") or "cycling"
        if sport != "cycling":
            return dict(out, status="skipped", note=f"sport={sport}")
        act, rows, bests = build_activity(msgs, titles.get(sha) or titles.get(path.name))
    except Exception as e:  # keep going; the file is recorded so it is not retried forever
        return dict(out, status="error", note=str(e)[:500])

    def i(v, k):
        return None if v is None else int(round(v * k))
    rows = [(r["t"], i(r["lat"], 1e6), i(r["lon"], 1e6), i(r["alt"], 10), i(r["dist"], 1),
             i(r["speed"], 100), r["power"], r["cadence"], r["hr"], i(r["temp"], 1), r["lr_balance"],
             r["extra"]) for r in rows]
    return dict(out, act=act, rows=rows, bests=bests, laps=msgs["lap"], devices=msgs["device_info"])


_reader = ()   # titles and known files, in each process that read_rides starts


def _start_reader(titles, known):
    import threading
    import time
    global _reader
    _reader = (titles, known)
    parent = os.getppid()

    def watch():   # don't outlive the app if it quits partway through
        while os.getppid() == parent:
            time.sleep(2)
        os._exit(0)
    threading.Thread(target=watch, daemon=True).start()


def _read_one(path, data):
    return read_ride(path, data, *_reader)


def read_rides(paths, titles, known):
    """read_ride for each path, in order. Many files are downloaded together and shared out over
    this Mac's cores. Each file is opened once: iCloud may have to download it to do that, and may
    take it off this Mac again straight after. One that can't be read stops the import, rather
    than being left out."""
    if len(paths) < 20:
        for p in paths:
            yield read_ride(p, p.read_bytes(), titles, known)
        return
    from collections import deque
    from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
    todo, reading, decoding = iter(paths), deque(), deque()   # a few ahead, not all: memory
    cores = os.cpu_count() or 4
    files = ThreadPoolExecutor(40)
    pool = ProcessPoolExecutor(cores, initializer=_start_reader, initargs=(titles, known))
    try:
        while True:
            while len(reading) < 80 and (p := next(todo, None)):
                reading.append((p, files.submit(p.read_bytes)))
            while reading and len(decoding) < 4 * cores:
                p, data = reading.popleft()
                decoding.append(pool.submit(_read_one, p, data.result()))
            if not decoding:
                return
            yield decoding.popleft().result()
    finally:
        files.shutdown(wait=False, cancel_futures=True)
        pool.shutdown(wait=False, cancel_futures=True)


def import_file(con, path, ride):
    """Import one .fit file, as read by read_ride. A newly imported ride's file is copied into FIT_DIR."""
    sha = ride["sha"]
    if con.execute("SELECT 1 FROM files WHERE sha256=?", (sha,)).fetchone():
        return "known"
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    base = dict(sha256=sha, path=str(path), size_bytes=ride["size"], imported_at=now)
    if "status" in ride:
        insert(con, "files", dict(base, status=ride["status"], note=ride["note"]))
        return ride["status"]
    act = ride["act"]

    # The same ride can arrive from two sources (e.g. Zwift and its copy in Garmin
    # Connect); the bytes differ, so match on start time and distance.
    dup = con.execute(
        "SELECT id FROM activities WHERE abs(start_ts-?)<=120 AND abs(coalesce(distance_m,0)-?)<=max(200,0.02*?)",
        (act["start_ts"], act["distance_m"] or 0, act["distance_m"] or 0)).fetchone()
    if dup:
        insert(con, "files", dict(base, status="duplicate", activity_id=dup[0],
                                  note="same start time and distance as an existing ride"))
        return "duplicate"

    keep = FIT_DIR / path.name
    if path.resolve().parent != FIT_DIR.resolve():
        if keep.exists() and sha256_of(keep) != sha:
            keep = FIT_DIR / f"{path.stem}_{sha[:8]}.fit"
        write_atomic(keep, path.read_bytes())
    base["path"] = str(keep)
    insert(con, "files", dict(base, status="imported"))
    aid = insert(con, "activities", dict(act, file_sha256=sha))
    con.execute("UPDATE files SET activity_id=? WHERE sha256=?", (aid, sha))
    con.executemany("INSERT INTO records VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", ((aid, *r) for r in ride["rows"]))
    for i, lap in enumerate(ride["laps"]):
        core = {"start_time", "total_elapsed_time", "total_timer_time", "total_distance", "avg_power",
                "max_power", "avg_heart_rate", "max_heart_rate", "avg_cadence", "enhanced_avg_speed",
                "avg_speed", "total_ascent", "lap_trigger"}
        insert(con, "laps", dict(
            activity_id=aid, idx=i, start_time=lap.get("start_time"),
            elapsed_s=lap.get("total_elapsed_time"), timer_s=lap.get("total_timer_time"),
            distance_m=lap.get("total_distance"), avg_power=lap.get("avg_power"),
            max_power=lap.get("max_power"), avg_hr=nz(lap.get("avg_heart_rate")),
            max_hr=nz(lap.get("max_heart_rate")), avg_cadence=lap.get("avg_cadence"),
            avg_speed=pick(lap, "enhanced_avg_speed", "avg_speed"), ascent_m=lap.get("total_ascent"),
            trigger=lap.get("lap_trigger"),
            extra=json.dumps({k: v for k, v in lap.items() if k not in core}, separators=(",", ":"))))
    for i, d in enumerate(ride["devices"]):
        core = {"device_index", "manufacturer", "garmin_product", "product", "product_name",
                "serial_number", "software_version", "device_type", "antplus_device_type",
                "local_device_type", "source_type", "battery_status"}
        insert(con, "devices", dict(
            activity_id=aid, idx=i, device_index=str(d.get("device_index")),
            manufacturer=d.get("manufacturer") and str(d.get("manufacturer")),
            product=str(pick(d, "garmin_product", "product_name", "product")),
            serial_number=d.get("serial_number") and str(d.get("serial_number")),
            software_version=d.get("software_version") and str(d.get("software_version")),
            device_type=str(pick(d, "device_type", "antplus_device_type", "local_device_type")),
            source_type=d.get("source_type"), battery_status=d.get("battery_status"),
            extra=json.dumps({k: v for k, v in d.items() if k not in core}, separators=(",", ":"))))
    con.executemany("INSERT INTO power_bests VALUES (?,?,?)",
                    [(aid, d, w) for d, w in ride["bests"].items()])
    return "imported"


def import_paths(paths, quick=False):
    """Import .fit files. quick: only add the new rides' efforts on existing segments (seconds),
    leaving the full segment rebuild to the caller (see rebuild_in_background)."""
    files, titles = [], load_titles()
    for p in paths:
        p = Path(p).expanduser()
        if p.is_dir():
            files += sorted(x for x in p.rglob("*") if x.suffix.lower() == ".fit")
        elif p.suffix.lower() == ".fit":
            files.append(p)
        else:
            print(f"not a .fit file or folder: {p}", file=sys.stderr)
    # Oldest first, Zwift before Garmin on ties, so a Zwift original wins over its Garmin copy.
    files.sort(key=lambda f: (f.name[:10], "zwift" not in str(f).lower()))
    con = connect()
    try:
        return _import_files(con, files, titles, quick)
    finally:
        con.close()   # also after an error, so a half-done import doesn't keep the database locked


def _import_files(con, files, titles, quick):
    newest_before = con.execute("SELECT coalesce(max(id), 0) FROM activities").fetchone()[0]
    counts = {}
    known = {r[0] for r in con.execute("SELECT sha256 FROM files")}
    for i, (f, ride) in enumerate(zip(files, read_rides(files, titles, known)), 1):
        status = import_file(con, f, ride)
        counts[status] = counts.get(status, 0) + 1
        if status != "known":
            print(f"[{i}/{len(files)}] {status:9} {f.name}")
        if i % 50 == 0:
            con.commit()
    con.commit()
    print("summary:", ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "no .fit files found")
    if counts.get("imported"):
        name_portal_rides(con)
        if quick:
            fill_route_cells(con)
            fill_route_lines(con)
            segments.add_efforts(con, [r[0] for r in con.execute("SELECT id FROM activities WHERE id > ?", (newest_before,))])
        else:
            rebuild_segments(con)
    con.close()
    return counts


def sync_new(since=None, quick=False):
    """Download new rides from Garmin and import them. Returns the number of rides added.
    Downloads go to a temporary folder; only rides that are new (not a duplicate of one
    you have) are kept, in FIT_DIR."""
    import tempfile
    import garmin
    con = connect()
    con.execute("CREATE TABLE IF NOT EXISTS garmin_seen (garmin_id TEXT PRIMARY KEY, seen_at TEXT)")
    seen = {r[0] for r in con.execute("SELECT garmin_id FROM garmin_seen")}
    last = con.execute("SELECT max(start_ts) FROM activities").fetchone()[0]
    con.close()
    if not since:
        since = (dt.date.fromtimestamp(last) - dt.timedelta(days=2)).isoformat() if last else "2000-01-01"
    with tempfile.TemporaryDirectory() as tmp:
        got = garmin.sync(Path(tmp), since, seen)
        print(f"{len(got)} new file(s) from Garmin")
        if not got:
            return 0
        save_titles({p.name: t for _, p, t in got if t})
        added = import_paths([p for _, p, _ in got], quick).get("imported", 0)
    con = connect()
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    con.executemany("INSERT OR IGNORE INTO garmin_seen VALUES (?, ?)", [(aid, now) for aid, _, _ in got])
    con.commit()
    con.close()
    return added


# The app's Import page: where each kind of ride comes from, and importing files you pick.
ZWIFT_FOLDER = Path.home() / "Documents" / "Zwift" / "Activities"   # Zwift on this Mac saves each ride here
INCOMING = APP_DIR / "incoming"   # files sent from the Import page, until they're imported


def import_status():
    import garmin
    import peloton
    con = connect()
    by_source = dict(con.execute("SELECT source, count(*) FROM activities GROUP BY source").fetchall())
    con.close()
    g = {"has_key": garmin.has_key(), "key_page": garmin.KEY_PAGE}
    if g["has_key"]:
        when = garmin.key_expiry()
        g.update(expires=when.isoformat(), days_left=(when - dt.date.today()).days)
    return {"garmin": g, "rides": by_source,
            "peloton": {"signed_in": peloton.has_login(),
                        "csv": dt.date.fromtimestamp(PELOTON_CSV.stat().st_mtime).isoformat() if PELOTON_CSV.exists() else None},
            "zwift": {"folder": str(ZWIFT_FOLDER) if ZWIFT_FOLDER.is_dir() else None}}


def _batch_dir(batch):
    if not re.fullmatch(r"\d{1,20}", str(batch)):
        raise ValueError("bad batch")
    return INCOMING / str(batch)


def save_upload(batch, name, data):
    """Keep one file sent from the Import page: a .fit, a .fit.gz, or a .zip of them (an export
    from Garmin or another ride site)."""
    import gzip
    import io
    import zipfile
    d = _batch_dir(batch)
    d.mkdir(parents=True, exist_ok=True)
    name = Path(name).name
    def put(n, b):
        n = Path(n).name
        if n.lower().endswith(".fit.gz"):
            n, b = n[:-3], gzip.decompress(b)
        if n.lower().endswith(".fit"):
            out = d / n
            if out.exists():
                out = d / f"{out.stem}_{len(list(d.iterdir()))}.fit"
            out.write_bytes(b)
            return 1
        return 0
    if name.lower().endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            return sum(put(i.filename, z.read(i)) for i in z.infolist() if not i.is_dir())
    return put(name, data)


def import_batch(batch):
    import shutil
    d = _batch_dir(batch)
    try:
        counts = import_paths([d], quick=True) if d.exists() else {}
    finally:
        shutil.rmtree(d, ignore_errors=True)
    if counts.get("imported"):
        rebuild_in_background()
    return counts


def cmd_import(args):
    import_paths(args.paths or [FIT_DIR])
    if not args.paths and PELOTON_CSV.exists():
        import_peloton(PELOTON_CSV)


def cmd_sync(args):
    import garmin
    try:
        sync_new(args.since)
    except garmin.GarminError as e:
        sys.exit(str(e))


def cmd_rebuild(args):
    con = connect()
    rebuild_segments(con)
    con.execute("VACUUM")
    con.close()


def cmd_rebuild_db(args):
    rebuild_db()


def cmd_peloton(args):
    import_peloton(args.csv)


def cmd_open(args, window=False):
    """Serve the app on localhost. In a browser (`open`): open a tab, and quit a little after
    the last tab closes. For the Rides window (`serve`): run until the window app stops us."""
    import functools
    import http.server
    import subprocess
    import threading
    import time
    import urllib.request

    url = f"http://localhost:{PORT}/"
    try:  # already running: just show it
        urllib.request.urlopen(url + "api/ping", timeout=2)
        if not window:
            subprocess.run(["open", url])
        return
    except Exception:
        pass

    timeout = 180  # browsers slow timers in background tabs to about once a minute
    state = {"seen": time.time()}
    sync_lock = threading.Lock()

    # No database on this Mac yet (a new Mac, or it was deleted): make it from iCloud Drive › Rides.
    # The page waits for it; syncing waits too (it needs sync_lock).
    ready = threading.Event()
    if DB_PATH.exists() or not (any(FIT_DIR.glob("*.fit")) or PELOTON_CSV.exists()):
        ready.set()
    else:
        def first_build():
            with sync_lock:
                try:
                    rebuild_db()
                except Exception as e:   # not an empty database: the next start tries again
                    print("rebuild failed:", e)
                    state["build_error"] = f"Couldn't set up your rides from {SYNC_DIR}: {e}. Reopen Rides to try again."
            ready.set()
        threading.Thread(target=first_build, daemon=True).start()

    class Handler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def end_headers(self):
            if not self.path.startswith("/tiles/"):   # map tiles say how long to keep them themselves
                self.send_header("Cache-Control", "no-cache")
            super().end_headers()

        def translate_path(self, path):
            if path.split("?")[0] == "/rides.sqlite":
                return str(web_db())
            m = re.fullmatch(r"/zwift-maps/([a-z-]+)\.png", path.split("?")[0])
            if m:   # zwiftmap.com's world maps, downloaded once and kept in App Support
                try:
                    return str(zwift_map(m.group(1)))
                except Exception as e:
                    print("zwift map:", e)
            return super().translate_path(path)

        def reply(self, code, body=None):
            data = json.dumps(body).encode() if body is not None else b""
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def foreign(self):
            """A request another web page made (or one through a DNS-rebinding trick): only this
            app's own pages may read the data or change anything."""
            own = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
            origin = self.headers.get("Origin")
            if self.headers.get("Host") not in own or (origin and origin.split("//")[-1] not in own):
                self.send_error(403)
                return True
            return False

        def do_HEAD(self):
            if not self.foreign():
                super().do_HEAD()

        def do_GET(self):
            if self.foreign():
                return
            if self.path.startswith("/api/ping"):
                state["seen"] = time.time()
                return self.reply(200, {"ok": True, "rebuilding": not ready.is_set()})
            if self.path.split("?")[0] == "/rides.sqlite":
                ready.wait()
                if state.get("build_error"):
                    return self.reply(503, {"error": state["build_error"]})
            if self.path.startswith("/api/road"):   # a road's shape, for "rides on this road"
                import urllib.parse
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                try:
                    return self.reply(200, get_road(qs["name"][0], qs.get("city", [""])[0], qs.get("state", [""])[0]))
                except Exception as e:
                    return self.reply(200, {"error": f"Couldn't get that road's shape ({e})."})
            if self.path.startswith("/api/town?"):   # coordinates -> town name, for naming a planned route
                import urllib.parse
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                lookup = place_lookup()
                try:
                    p = lookup(round(float(qs["lat"][0]), 3), round(float(qs["lon"][0]), 3)) or {}
                finally:
                    lookup.save()
                return self.reply(200, {"town": p.get("town"), "road": p.get("road")})
            if self.path.startswith("/api/place"):   # place name -> coordinates, for "segments near"
                import urllib.parse
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                try:
                    return self.reply(200, find_place(qs.get("q", [""])[0], qs.get("lat", [None])[0], qs.get("lon", [None])[0]))
                except Exception as e:
                    return self.reply(200, {"error": f"Couldn't look that place up ({e})."})
            m = re.match(r"^/tiles/(\d+)/(\d+)/(\d+)\.png", self.path)
            if m:   # grey OpenStreetMap tiles, cached on disk
                try:
                    data = grey_tile(*map(int, m.groups()))
                except Exception as e:
                    return self.reply(502, {"error": str(e)})
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "max-age=2592000")
                self.end_headers()
                return self.wfile.write(data)
            if self.path.startswith("/api/brouter?"):   # the Plan page's routes, from the router on this Mac
                import urllib.parse
                import router
                query = urllib.parse.urlparse(self.path).query
                qs = urllib.parse.parse_qs(query)
                try:
                    pts = [tuple(map(float, p.split(","))) for p in qs["lonlats"][0].split("|")]
                    text = router.route(query, pts)
                except Exception as e:
                    print("router:", e)
                    text = None
                if text and text.startswith("{"):
                    data = text.encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    return self.wfile.write(data)
                return self.reply(200, {"fallback": True, "status": router.status()})
            if self.path.startswith("/api/routes"):   # saved planned routes
                return self.reply(200, list_routes())
            if self.path.startswith("/api/route?"):
                import urllib.parse
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                try:
                    return self.reply(200, {"gpx": route_path(qs.get("name", [""])[0]).read_text()})
                except (OSError, ValueError) as e:
                    return self.reply(200, {"error": f"Couldn't open that route ({e})."})
            return super().do_GET()

        def do_POST(self):
            if self.foreign():
                return
            if self.path.startswith("/api/q"):   # the page's reads of second-by-second records
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                try:
                    return self.reply(200, read_query(body["sql"], body.get("params", [])))
                except (sqlite3.Error, KeyError) as e:
                    return self.reply(200, {"error": str(e)})
            if self.path.startswith("/api/bye"):
                state["seen"] = time.time() - timeout + 15  # quit soon unless another tab pings
                return self.reply(204)
            if self.path.startswith("/api/sync"):
                import garmin
                with sync_lock:
                    if state.get("build_error"):
                        return self.reply(200, {"added": 0, "error": state["build_error"]})
                    try:
                        added = sync_new(quick=True) if garmin.has_key() else 0
                        if added:
                            rebuild_in_background()
                        import peloton
                        if peloton.has_login():   # new Peloton classes, with their second-by-second data
                            try:
                                c, _ = import_peloton_streams()
                                added += c.get("new class", 0)
                            except Exception as e:   # Peloton trouble shouldn't stop the Garmin sync
                                print("peloton sync failed:", e)
                        c = connect()
                        n, newest = c.execute("SELECT count(*), max(start_ts) FROM activities").fetchone()
                        c.close()
                        out = {"added": added, "rides": n, "newest": newest, "key_page": garmin.KEY_PAGE,
                               "no_key": not garmin.has_key()}
                        if garmin.has_key():
                            when = garmin.key_expiry()
                            out.update(key_expires=when.isoformat(), key_days_left=(when - dt.date.today()).days)
                        return self.reply(200, out)
                    except garmin.GarminError as e:
                        return self.reply(200, {"added": 0, "error": str(e), "key_expired": e.expired,
                                                "key_page": garmin.KEY_PAGE})
                    except Exception as e:
                        return self.reply(200, {"added": 0, "error": f"Sync failed: {e}"})
            if self.path.startswith("/api/import/"):   # the Import page
                import urllib.parse
                import peloton
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n)
                route_ = urllib.parse.urlparse(self.path).path.removeprefix("/api/import/")
                try:
                    if route_ == "status":
                        return self.reply(200, import_status())
                    if route_ == "file":   # one file; "run" imports them all once they're here
                        return self.reply(200, {"ok": True, "fit": save_upload(qs["batch"][0], qs["name"][0], raw)})
                    if route_ == "run":
                        with sync_lock:
                            return self.reply(200, {"ok": True, "counts": import_batch(json.loads(raw)["batch"])})
                    if route_ == "zwift-folder":
                        with sync_lock:
                            counts = import_paths([ZWIFT_FOLDER], quick=True)
                        if counts.get("imported"):
                            rebuild_in_background()
                        return self.reply(200, {"ok": True, "counts": counts})
                    if route_ == "peloton-csv":
                        import tempfile
                        with tempfile.TemporaryDirectory() as tmp, sync_lock:
                            f = Path(tmp) / "workouts.csv"
                            f.write_bytes(raw)
                            return self.reply(200, {"ok": True, "counts": import_peloton(f)})
                    if route_ == "peloton-login":
                        body = json.loads(raw)
                        try:
                            peloton.sign_in(body["email"].strip(), body["password"])
                        except peloton.PelotonError as e:
                            bad = "HTTP 401" in str(e) or "HTTP 400" in str(e) or "HTTP 403" in str(e)
                            return self.reply(200, {"ok": False, "error": "Peloton didn't accept that email and password."
                                                    if bad else str(e)})
                        return self.reply(200, {"ok": True})
                    if route_ == "peloton-logout":
                        peloton.sign_out()
                        return self.reply(200, {"ok": True})
                    if route_ == "peloton-sync":
                        with sync_lock:
                            c, _ = import_peloton_streams()
                        return self.reply(200, {"ok": True, "counts": c})
                except Exception as e:
                    return self.reply(200, {"ok": False, "error": str(e)})
                return self.reply(404)
            if self.path.startswith("/api/route"):   # save, delete or show a planned route
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                try:
                    path = route_path(body.get("name"))
                    if self.path.startswith("/api/route/save"):
                        ROUTES_DIR.mkdir(parents=True, exist_ok=True)
                        path.write_text(body["gpx"])
                        return self.reply(200, {"ok": True, "path": str(path)})
                    if self.path.startswith("/api/route/rename"):
                        old = route_path(body["old"])
                        if path.exists() and path != old and path.name.lower() != old.name.lower():
                            raise ValueError(f'There\'s already a route called "{path.stem}".')
                        name = re.sub(r"[<>&]", "", path.stem)
                        gpx = re.sub(r"<name>.*?</name>", f"<name>{name}</name>", old.read_text())   # its name inside the file too
                        old.unlink()
                        path.write_text(gpx)
                        return self.reply(200, {"ok": True})
                    if self.path.startswith("/api/route/delete"):
                        path.unlink(missing_ok=True)
                        return self.reply(200, {"ok": True})
                    if self.path.startswith("/api/route/reveal"):
                        subprocess.run(["open", "-R", str(path)])
                        return self.reply(200, {"ok": True})
                except (OSError, ValueError, KeyError) as e:
                    return self.reply(200, {"ok": False, "error": str(e)})
            if self.path.startswith("/api/key"):   # a new Garmin key pasted into the app
                import garmin
                n = int(self.headers.get("Content-Length") or 0)
                key = json.loads(self.rfile.read(n) or b"{}").get("key", "")
                try:
                    when = garmin.save_key(key)
                    return self.reply(200, {"ok": True, "key_expires": when.isoformat()})
                except garmin.GarminError as e:
                    return self.reply(200, {"ok": False, "error": "Garmin didn't accept that key. Check you copied "
                                                         "all of it." if e.expired else str(e)})
            self.reply(404)

    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", PORT), functools.partial(Handler, directory=str(ROOT / "web")))

    parent = os.getppid()

    def watchdog():
        while True:
            time.sleep(5)
            if window:
                if os.getppid() != parent:  # the Rides window app went away
                    break
            elif time.time() - state["seen"] > timeout and not sync_lock.locked():
                break
        print("app closed; stopping")
        import router
        router.stop()
        server.shutdown()

    threading.Thread(target=watchdog, daemon=True).start()

    def on_term(*_):   # stopped from outside: take the Plan page's router down too
        import router
        router.stop()
        os._exit(0)
    import signal
    signal.signal(signal.SIGTERM, on_term)
    try:
        import router
        router.tidy()   # map data for the Plan page that hasn't been used in a while
        threading.Thread(target=tidy_tiles, daemon=True).start()
    except Exception as e:
        print("router tidy:", e)
    print(f"Rides at {url}")
    if not window:
        subprocess.run(["open", url])
    server.serve_forever()


def cmd_serve(args):
    cmd_open(args, window=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("open", help="sync, then open the app (stops when you close it)")
    p.set_defaults(fn=cmd_open)
    p = sub.add_parser("serve", help="run the app server for the Rides window")
    p.set_defaults(fn=cmd_serve)
    p = sub.add_parser("import", help="add .fit files")
    p.add_argument("paths", nargs="*")
    p.set_defaults(fn=cmd_import)
    p = sub.add_parser("sync", help="download new rides from Garmin Connect and import them")
    p.add_argument("--since", help="YYYY-MM-DD (default: two days before the newest ride)")
    p.set_defaults(fn=cmd_sync)
    p = sub.add_parser("import-peloton", help="add classes from Peloton's workouts CSV export")
    p.add_argument("csv")
    p.set_defaults(fn=cmd_peloton)
    p = sub.add_parser("sync-peloton", help="download second-by-second data for your Peloton classes")
    p.add_argument("--offline", action="store_true", help="only import data already downloaded")
    p.set_defaults(fn=lambda a: import_peloton_streams(download=not a.offline))
    p = sub.add_parser("rebuild", help="make the database again from iCloud Drive › Rides")
    p.set_defaults(fn=cmd_rebuild_db)
    p = sub.add_parser("rebuild-segments", help="recompute segments from the database")
    p.set_defaults(fn=cmd_rebuild)
    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
