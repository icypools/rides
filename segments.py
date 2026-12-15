"""Segments: auto-detected climbs and sprints on repeated routes, plus named segments
from segments.json. Everything here is recomputed from the records table, so
`ride.py rebuild-segments` can be run at any time.
"""
import json
import os
import re
import math
from pathlib import Path

import numpy as np

SEGMENTS_FILE = Path(__file__).resolve().parent / "segments.json"

EARTH_R = 6_371_000.0

# Detection thresholds
GRID_M = 25            # resample step along the route for climb detection
CLIMB_MIN_GAIN = 30    # m
CLIMB_MIN_LEN = 400    # m
CLIMB_MIN_GRADE = 3.0  # %
KICK_MIN_LEN = 200     # m: short steep pitches ("kicks") are climbs too
KICK_MAX_LEN = 1200    # m
KICK_MIN_GAIN = 15     # m
KICK_MIN_GRADE = 6.0   # % average
KICK_EDGE_GRADE = 4.0  # % over 100 m: where a kick starts and ends
SPRINT_LEN = 400       # m
SPRINT_MAX_GRADE = 1.5  # %
SPRINT_SPEEDUP = 1.25  # sprint avg speed vs ride avg moving speed
CLUSTER_R = 80         # m: candidate starts/ends this close are the same segment
MIN_RIDES = 2          # a route must repeat to become a segment
MIN_SPRINT_RIDES = 3   # ... and a sprint must have been the ride's sprint at least this often

SCHEMA = """
CREATE TABLE IF NOT EXISTS segments (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  kind TEXT NOT NULL,             -- climb | sprint | custom
  origin TEXT NOT NULL,           -- auto | named (segments.json)
  world TEXT NOT NULL,            -- outdoor or the Zwift world
  start_lat REAL, start_lon REAL, end_lat REAL, end_lon REAL,
  distance_m REAL, elev_gain_m REAL, avg_grade REAL,
  polyline TEXT,                  -- JSON [[lat, lon], ...]
  effort_count INTEGER
);
CREATE TABLE IF NOT EXISTS segment_efforts (
  id INTEGER PRIMARY KEY,
  segment_id INTEGER NOT NULL,
  activity_id INTEGER NOT NULL,
  start_t INTEGER, end_t INTEGER,  -- seconds since activity start
  elapsed_s REAL, distance_m REAL,
  avg_power REAL, avg_hr REAL, avg_cadence REAL, avg_speed REAL,
  rank INTEGER                     -- 1 = fastest ever on this segment
);
CREATE INDEX IF NOT EXISTS efforts_segment ON segment_efforts(segment_id);
CREATE INDEX IF NOT EXISTS efforts_activity ON segment_efforts(activity_id);
"""


def ensure_schema(con):
    con.executescript(SCHEMA)


def dist_m(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * EARTH_R * math.asin(math.sqrt(a))


def dist_vec(lat, lon, lat0, lon0):
    """Fast equirectangular distance (m) from arrays to one point; fine below ~50 km."""
    k = math.cos(math.radians(lat0))
    dy = (lat - lat0) * (math.pi / 180) * EARTH_R
    dx = (lon - lon0) * (math.pi / 180) * EARTH_R * k
    return np.hypot(dx, dy)


class Track:
    def __init__(self, aid, world, t, lat, lon, alt, power, hr, cad):
        self.aid, self.world = aid, world
        self.t = np.asarray(t, float)
        self.lat = np.asarray(lat, float)
        self.lon = np.asarray(lon, float)
        self.alt = np.array([np.nan if a is None else a for a in alt], float)
        self.power = np.array([np.nan if v is None else v for v in power], float)
        self.hr = np.array([np.nan if v is None else v for v in hr], float)
        self.cad = np.array([np.nan if v is None else v for v in cad], float)
        k = math.cos(math.radians(float(np.mean(self.lat))))
        dy = np.diff(self.lat) * (math.pi / 180) * EARTH_R
        dx = np.diff(self.lon) * (math.pi / 180) * EARTH_R * k
        step = np.hypot(dx, dy)
        step[step > 500] = 0  # GPS jumps / teleports in Zwift
        self.d = np.concatenate([[0.0], np.cumsum(step)])
        self.bbox = (self.lat.min(), self.lat.max(), self.lon.min(), self.lon.max())


def load_tracks(con):
    worlds = dict(con.execute("SELECT id, world FROM activities"))
    rows = con.execute(
        "SELECT activity_id, t, lat_e6/1e6, lon_e6/1e6, alt_dm/10.0, power, hr, cadence FROM records "
        "WHERE lat_e6 IS NOT NULL ORDER BY activity_id, t")
    tracks, cur, buf = [], None, None
    for r in rows:
        if r[0] != cur:
            if buf and len(buf[0]) > 10:
                tracks.append(Track(cur, worlds.get(cur), *buf))
            cur, buf = r[0], ([], [], [], [], [], [], [])
        for i in range(7):
            buf[i].append(r[i + 1])
    if buf and len(buf[0]) > 10:
        tracks.append(Track(cur, worlds.get(cur), *buf))
    return tracks


# ---------------------------------------------------------------- detection

def detect_climbs(tr, sign=1):
    """Sustained climbs (sign=1), or descents (sign=-1: the same search on the inverted profile)."""
    ok = ~np.isnan(tr.alt)
    if ok.sum() < 20 or tr.d[-1] < CLIMB_MIN_LEN:
        return []
    grid = np.arange(0, tr.d[-1], GRID_M)
    alt = sign * np.interp(grid, tr.d[ok], tr.alt[ok])
    k = 5
    alt = np.convolve(np.pad(alt, (k // 2, k // 2), mode="edge"), np.ones(k) / k, mode="valid")
    out = []
    i0 = peak = 0
    for j in range(1, len(alt)):
        if alt[j] > alt[peak]:
            peak = j
        gain = alt[peak] - alt[i0]
        tol = min(25.0, max(10.0, 0.15 * gain))
        if alt[peak] - alt[j] > tol or j == len(alt) - 1:
            a, b = trim_flat(alt, i0, peak)
            length, gain = (b - a) * GRID_M, alt[b] - alt[a]
            if length and gain >= CLIMB_MIN_GAIN and length >= CLIMB_MIN_LEN and 100 * gain / length >= CLIMB_MIN_GRADE:
                out.append(("climb" if sign > 0 else "descent", grid[a], grid[b]))
            i0 = peak = j
        elif alt[j] < alt[i0]:
            i0 = peak = j
    return out


def trim_flat(alt, a, b, w=4, grade=2.0):
    """Drop flat road at either end of a climb: start where it kicks up, stop where it levels off
    (judged over w grid steps, i.e. 100 m)."""
    rise = grade / 100 * w * GRID_M
    while b - a > w and alt[a + w] - alt[a] < rise:
        a += 1
    while b - a > w and alt[b] - alt[b - w] < rise:
        b -= 1
    return a, b


def detect_kicks(tr):
    """Short steep pitches (a few hundred metres at 6%+) that are too small to count as climbs."""
    ok = ~np.isnan(tr.alt)
    if ok.sum() < 20 or tr.d[-1] < KICK_MIN_LEN:
        return []
    grid = np.arange(0, tr.d[-1], GRID_M)
    alt = np.interp(grid, tr.d[ok], tr.alt[ok])
    alt = np.convolve(np.pad(alt, (1, 1), mode="edge"), np.ones(3) / 3, mode="valid")
    w = 4   # 100 m
    steep = np.zeros(len(alt), bool)
    g = (alt[w:] - alt[:-w]) / (w * GRID_M) * 100
    for i in np.nonzero(g >= KICK_EDGE_GRADE)[0]:
        steep[i:i + w + 1] = True
    out, i = [], 0
    while i < len(steep):
        if not steep[i]:
            i += 1
            continue
        j = i
        while j + 1 < len(steep) and steep[j + 1]:
            j += 1
        a, b = trim_flat(alt, i, j, grade=KICK_EDGE_GRADE)
        length, gain = (b - a) * GRID_M, alt[b] - alt[a]
        if KICK_MIN_LEN <= length <= KICK_MAX_LEN and gain >= KICK_MIN_GAIN and 100 * gain / length >= KICK_MIN_GRADE:
            out.append(("climb", grid[a], grid[b]))
        i = j + 1
    return out


def detect_sprint(tr):
    """At most one per ride: the fastest flat stretch, if it was clearly an effort."""
    dur = tr.t[-1] - tr.t[0]
    if tr.d[-1] < 3 * SPRINT_LEN or dur <= 0:
        return []
    ride_speed = tr.d[-1] / dur
    j = np.searchsorted(tr.d, tr.d + SPRINT_LEN)
    valid = j < len(tr.d)
    idx = np.nonzero(valid)[0]
    if not len(idx):
        return []
    jj = j[idx]
    dt = tr.t[jj] - tr.t[idx]
    dt[dt <= 0] = np.inf
    speed = (tr.d[jj] - tr.d[idx]) / dt
    if not np.isnan(tr.alt).all():
        grade = 100 * np.abs(np.nan_to_num(tr.alt[jj] - tr.alt[idx])) / SPRINT_LEN
        speed[grade > SPRINT_MAX_GRADE] = 0
    best = int(np.argmax(speed))
    if speed[best] < SPRINT_SPEEDUP * ride_speed:
        return []
    i = idx[best]
    return [("sprint", tr.d[i], tr.d[jj[best]])]


def candidate(tr, kind, d0, d1):
    i0 = int(np.searchsorted(tr.d, d0))
    i1 = min(int(np.searchsorted(tr.d, d1)), len(tr.d) - 1)
    if i1 - i0 < 3:
        return None
    return dict(kind=kind, world=tr.world, aid=tr.aid, i0=i0, i1=i1,
                start=(tr.lat[i0], tr.lon[i0]), end=(tr.lat[i1], tr.lon[i1]),
                length=tr.d[i1] - tr.d[i0], tr=tr)


def cluster(cands):
    clusters = []
    for c in sorted(cands, key=lambda c: -c["length"]):
        for cl in clusters:
            r = cl[0]
            if (r["kind"] == c["kind"] and r["world"] == c["world"]
                    and abs(r["length"] - c["length"]) <= 0.15 * r["length"]
                    and dist_m(*r["start"], *c["start"]) < CLUSTER_R
                    and dist_m(*r["end"], *c["end"]) < CLUSTER_R):
                cl.append(c)
                break
        else:
            clusters.append([c])
    need = lambda cl: MIN_SPRINT_RIDES if cl[0]["kind"] == "sprint" else MIN_RIDES
    return [cl for cl in clusters if len({c["aid"] for c in cl}) >= need(cl)]


def polyline_of(tr, i0, i1, step_m=40):
    out, last = [], -1e9
    for i in range(i0, i1 + 1):
        if tr.d[i] - last >= step_m or i == i1:
            out.append([round(float(tr.lat[i]), 6), round(float(tr.lon[i]), 6)])
            last = tr.d[i]
    return out


def overlap(a, b):
    """Shared length of two segments (same direction) as a fraction of the longer one."""
    R = 30 if a["world"] != "outdoor" else 50
    pa, pb = np.array(a["polyline"]), np.array(b["polyline"])
    if len(pa) < 2 or len(pb) < 2:
        return 0.0
    def near(p, q):   # for each point of p: index of the closest point of q, if within R
        idx = []
        for la, lo in p:
            dq = dist_vec(q[:, 0], q[:, 1], la, lo)
            k = int(np.argmin(dq))
            idx.append(k if dq[k] < R else -1)
        return np.array(idx)
    ia = near(pa, pb)
    hit = ia >= 0
    if hit.sum() < 2 or (np.diff(ia[hit]) > 0).mean() < 0.5:   # not shared, or ridden the other way
        return 0.0
    shared = hit.mean() * a["distance_m"]
    return shared / max(a["distance_m"], b["distance_m"])


def part_of_named(seg, named):
    """An auto segment that is a piece of a named climb is called after it, e.g. "Ventoux KOM, top 10.0 km".
    Returns (name, the named climb's name) or None."""
    if seg["kind"] != "climb" or seg["world"] == "outdoor":   # outdoors the road names already say where
        return None
    for o in named:
        if o["world"] != seg["world"] or o["distance_m"] <= seg["distance_m"]:
            continue
        if overlap(seg, o) * o["distance_m"] / seg["distance_m"] < 0.9:
            continue
        km = f"{seg['distance_m'] / 1000:.1f} km"
        if dist_m(*seg["end"], *o["end"]) < 300:
            where = f"top {km}" if seg["kind"] == "climb" else f"last {km}"
        elif dist_m(*seg["start"], *o["start"]) < 300:
            where = f"first {km}"
        else:
            where = f"middle {km}"
        return f"{o['name']}, {where}", o["name"]
    return None


def classify(detected, grade):
    """Label by what the road actually does: never call a downhill a climb."""
    if grade is None:
        return detected
    if grade >= 2:
        return "climb"
    if grade <= -1:
        return "descent"
    return "sprint" if detected == "sprint" else "flat"


def seg_from(tr, i0, i1, kind, origin, name=None):
    alts = tr.alt[i0:i1 + 1]
    gain = net = None
    if not np.isnan(alts).all():
        a = alts[~np.isnan(alts)]
        k = min(5, len(a))
        sm = np.convolve(np.pad(a, (k // 2, k - 1 - k // 2), mode="edge"), np.ones(k) / k, mode="valid")
        gain = float(np.clip(np.diff(sm), 0, None).sum())
        net = float(sm[-1] - sm[0])
    length = float(tr.d[i1] - tr.d[i0])
    grade = 100 * net / length if net is not None and length else None
    if origin == "auto":
        kind = classify(kind, grade)
    seg = dict(kind=kind, origin=origin, world=tr.world,
               start=(float(tr.lat[i0]), float(tr.lon[i0])), end=(float(tr.lat[i1]), float(tr.lon[i1])),
               distance_m=length, elev_gain_m=gain, avg_grade=grade, polyline=polyline_of(tr, i0, i1))
    seg["name"] = name or auto_name(seg)
    return seg


def auto_name(seg):
    """Fallback name; rebuild() replaces it with a place-based one when it can."""
    where = "" if seg["world"] == "outdoor" else seg["world"].replace("-", " ").title() + " "
    return f"{where}{seg['kind']} {seg['distance_m'] / 1000:.1f} km".strip().capitalize()


def place_name(seg, efforts, titles, lookup):
    """Outdoors: road (and town) from OpenStreetMap. Zwift: the route you usually ride it on."""
    kind = seg["kind"]
    if seg["world"] != "outdoor":
        import collections
        import re
        world = seg["world"].replace("-", " ").title()
        routes = collections.Counter()
        for e in efforts:
            t = titles.get(e["activity_id"]) or ""
            t = re.sub(r"\s+in\s+[A-Z][\w ]*$", "", t).strip()   # "Road to Sky in Watopia" -> "Road to Sky"
            t = re.sub(r"\s+at \d+% Elevation$", "", t)            # "Climb Portal: X at 100% Elevation" -> "Climb Portal: X"
            if t and not re.match(r"^(Zwift|Workout|Zone|Endurance|SST|\d)", t):
                routes[t] += 1
        on = f" on {routes.most_common(1)[0][0]}" if routes else ""
        return f"{world} {kind}{on}"
    a, b = lookup(*seg["start"]), lookup(*seg["end"])
    if not a and not b:
        return None
    road_a, road_b = (a or {}).get("road"), (b or {}).get("road")
    town = (a or {}).get("town") or (b or {}).get("town")
    if road_a and road_b and road_a != road_b:
        where = f"{road_a} to {road_b}"
    else:
        where = road_a or road_b or "Unnamed road"
    return f"{where} {kind}" + (f", {town}" if town else "")


# ---------------------------------------------------------------- named segments

# Your own named segments (real roads, so real places) live with your data, outside the repo.
MY_SEGMENTS_FILE = Path(os.environ.get("RIDELOG_APP_DIR", "~/Library/Application Support/Ridelog")).expanduser() / "my-segments.json"


def load_named():
    out = []
    for f in (SEGMENTS_FILE, MY_SEGMENTS_FILE):
        if f.exists():
            out += json.loads(f.read_text()).get("segments", [])
    return out


def resolve_named(spec, tracks):
    """Find the shortest pass from start to end in any ride (or, with length_m, the one closest to
    that length) to use as the segment's route."""
    s, e = spec["start"], spec["end"]
    r = spec.get("radius_m", 40)
    want = spec.get("length_m")   # known length: pick the pass that matches it
    via = spec.get("via")         # a point the route must go through
    best = None
    for tr in tracks:
        if spec.get("world") and tr.world != spec["world"]:
            continue
        ds = dist_vec(tr.lat, tr.lon, *s)
        de = dist_vec(tr.lat, tr.lon, *e)
        for i0 in np.nonzero(ds < r)[0][::5]:
            after = i0 + np.nonzero(de[i0:] < r)[0]
            after = after[tr.d[after] - tr.d[i0] >= (0.8 * want if want else 100)]
            if not len(after):
                continue
            i1 = int(after[0])
            L = tr.d[i1] - tr.d[i0]
            if want and not 0.8 * want <= L <= 1.25 * want:
                continue
            if via and dist_vec(tr.lat[i0:i1 + 1], tr.lon[i0:i1 + 1], *via).min() > r:   # must pass this point
                continue
            score = abs(L - want) if want else L
            if L > 100 and (best is None or score < best[0]):
                best = (score, tr, int(i0), i1)
    if not best:
        return None
    _, tr, i0, i1 = best
    return seg_from(tr, i0, i1, spec.get("kind", "custom"), "named", spec["name"])


PORTAL_RE = re.compile(r"^Climb Portal: (.+?) at (\d+)% Elevation")


def portal_climbs(tracks, titles):
    """Every Zwift Climb Portal climb you have ridden, from the ride's title ("Climb Portal: Mt Fuji at
    100% Elevation in France"), as a named segment from the bottom of the climb to its highest point.
    Ridden once is enough. The portal sits in a different place in each world, so efforts come from
    the ride titles, not the map: one segment per climb (and per elevation %), whichever world."""
    rides = {}
    for tr in tracks:
        m = PORTAL_RE.match(titles.get(tr.aid) or "")
        if not m or tr.world == "outdoor" or np.all(np.isnan(tr.alt)):
            continue
        i1 = int(np.nanargmax(tr.alt))
        i0 = int(np.nanargmin(tr.alt[:i1 + 1]))
        if tr.d[i1] - tr.d[i0] >= 500:
            rides.setdefault((m[1].strip(), int(m[2])), []).append((tr, i0, i1))
    segs = []
    for (climb, pct), done in sorted(rides.items()):
        tr, i0, i1 = done[0]
        seg = seg_from(tr, i0, i1, "climb", "named", climb + (f" at {pct}%" if pct != 100 else "") + " · Climb Portal")
        seg["portal"] = True
        seg["efforts"] = [effort(t, a, b) for t, a, b in done]
        segs.append(seg)
    return segs


# ---------------------------------------------------------------- matching

def match(seg, tr):
    lat0, lat1, lon0, lon1 = tr.bbox
    m = 0.003
    for la, lo in (seg["start"], seg["end"]):
        if not (lat0 - m <= la <= lat1 + m and lon0 - m <= lo <= lon1 + m):
            return []
    R = 30 if seg["world"] != "outdoor" else 50
    L = seg["distance_m"]
    ds = dist_vec(tr.lat, tr.lon, *seg["start"])
    de = dist_vec(tr.lat, tr.lon, *seg["end"])
    poly = np.array(seg["polyline"])
    checks = poly[np.linspace(1, len(poly) - 2, min(8, max(len(poly) - 2, 1))).astype(int)] if len(poly) > 2 else poly
    efforts, i, n = [], 0, len(ds)
    near = ds < R
    while i < n:
        if not near[i]:
            i += 1
            continue
        j = i
        while j < n and near[j]:
            j += 1
        s = i + int(np.argmin(ds[i:j]))
        lo = int(np.searchsorted(tr.d, tr.d[s] + 0.85 * L))
        hi = int(np.searchsorted(tr.d, tr.d[s] + 1.2 * L + 2 * R))
        found = False
        if lo < n:
            win = de[lo:hi + 1]
            e = lo + int(np.argmin(win))
            if de[e] < R:
                seg_lat, seg_lon = tr.lat[s:e + 1], tr.lon[s:e + 1]
                if all(dist_vec(seg_lat, seg_lon, la, lo_).min() < 2.5 * R for la, lo_ in checks):
                    efforts.append(effort(tr, s, e))
                    found = True
                    i = e + 1
        if not found:
            i = j
    return efforts


def nanmean(a):
    a = a[~np.isnan(a)]
    return float(a.mean()) if len(a) else None


def effort(tr, s, e):
    elapsed = float(tr.t[e] - tr.t[s])
    dist = float(tr.d[e] - tr.d[s])
    return dict(activity_id=tr.aid, start_t=int(tr.t[s]), end_t=int(tr.t[e]), elapsed_s=elapsed,
                distance_m=dist, avg_power=nanmean(tr.power[s:e + 1]), avg_hr=nanmean(tr.hr[s:e + 1]),
                avg_cadence=nanmean(tr.cad[s:e + 1]), avg_speed=dist / elapsed if elapsed else None)


# ---------------------------------------------------------------- rebuild

def rebuild(con, lookup=lambda lat, lon: None):
    """`lookup(lat, lon)` -> {"road", "town"} or None, used to name outdoor segments."""
    ensure_schema(con)
    titles = dict(con.execute("SELECT id, title FROM activities"))
    print("segments: loading tracks ...")
    tracks = load_tracks(con)

    cands = []
    for tr in tracks:
        for kind, d0, d1 in detect_climbs(tr) + detect_climbs(tr, -1) + detect_kicks(tr) + detect_sprint(tr):
            c = candidate(tr, kind, d0, d1)
            if c:
                cands.append(c)
    clusters = cluster(cands)

    segs = []
    specs = load_named()
    hidden = [h for h in specs if h.get("hide")]   # {"hide": true, start, end}: drop that auto segment
    for spec in specs:
        if spec.get("hide"):
            continue
        seg = resolve_named(spec, tracks)
        if seg:
            segs.append(seg)
        else:
            print(f"segments: named segment not found in any ride: {spec['name']}")
    taken = {seg["name"] for seg in segs}
    segs += [seg for seg in portal_climbs(tracks, titles) if seg["name"] not in taken]
    named = list(segs)

    for cl in sorted(clusters, key=len, reverse=True):
        rep = cl[0]
        seg = seg_from(rep["tr"], rep["i0"], rep["i1"], rep["kind"], "auto")
        dup_r = 250
        if any(dist_m(*h["start"], *seg["start"]) < 150 and dist_m(*h["end"], *seg["end"]) < 150 for h in hidden):
            continue
        if any(o["kind"] in (seg["kind"], "custom") and o["world"] == seg["world"]
               and dist_m(*o["start"], *seg["start"]) < (150 if o in named else dup_r)
               and dist_m(*o["end"], *seg["end"]) < (150 if o in named else dup_r) for o in segs):
            continue
        # The same climb found in two lengths (e.g. from two routes): keep the named one, or the most ridden.
        if any(o["world"] == seg["world"] and (o["kind"] == seg["kind"] or (o in named and seg["kind"] == "climb"))
               and overlap(o, seg) >= 0.75 for o in segs):
            continue
        # Nothing extra on Climb Portal climbs: each is one segment.
        if any(o.get("portal") and o["world"] == seg["world"]
               and overlap(seg, o) * max(o["distance_m"], seg["distance_m"]) >= 0.5 * seg["distance_m"] for o in named):
            continue
        # A named climb with a bit of lead-in road is still that climb.
        if seg["kind"] == "climb" and any(
                o["world"] == seg["world"] and o["kind"] == "climb" and o["distance_m"] >= 0.5 * seg["distance_m"]
                and overlap(o, seg) * seg["distance_m"] / o["distance_m"] >= 0.85 for o in named):
            continue
        segs.append(seg)

    by_world = {}
    for tr in tracks:
        by_world.setdefault(tr.world, []).append(tr)
    con.execute("DELETE FROM segment_efforts")
    con.execute("DELETE FROM segments")
    total = 0
    ridden = {}
    for seg in segs:
        if seg.get("portal"):
            # Rides titled with this climb, plus any other portal ride that went on to ride it
            # (but not the same climb at another elevation %, which has its own segment).
            same = seg["name"].split(" · ")[0].split(" at ")[0]
            efforts = seg["efforts"] + [e for tr in by_world.get(seg["world"], [])
                                        if not (PORTAL_RE.match(titles.get(tr.aid) or "") or [None, ""])[1].strip() == same
                                        for e in match(seg, tr)]
        else:
            efforts = [e for tr in by_world.get(seg["world"], []) for e in match(seg, tr)]
        if seg["origin"] == "auto" and len({e["activity_id"] for e in efforts}) < MIN_RIDES:
            continue
        # Auto segments only ever ridden inside Climb Portal rides are bits of portal climbs or the
        # shared road to the portal: the climb's own segment covers that.
        if seg["origin"] == "auto" and efforts and all(PORTAL_RE.match(titles.get(e["activity_id"]) or "") for e in efforts):
            continue
        rides = {e["activity_id"] for e in efforts}
        ridden[seg["name"]] = rides
        if seg["origin"] == "auto":
            part = part_of_named(seg, named)
            # A piece of a named climb only earns its own row if some ride did the piece but not the whole.
            if part and rides <= ridden.get(part[1], set()):
                continue
            seg["name"] = (part and part[0]) or place_name(seg, efforts, titles, lookup) or seg["name"]
        sid = con.execute(
            "INSERT INTO segments (name, kind, origin, world, start_lat, start_lon, end_lat, end_lon, "
            "distance_m, elev_gain_m, avg_grade, polyline, effort_count) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (seg["name"], seg["kind"], seg["origin"], seg["world"], *seg["start"], *seg["end"],
             seg["distance_m"], seg["elev_gain_m"], seg["avg_grade"], json.dumps(seg["polyline"]),
             len(efforts))).lastrowid
        efforts.sort(key=lambda e: e["elapsed_s"])
        for rank, e in enumerate(efforts, 1):
            con.execute(
                "INSERT INTO segment_efforts (segment_id, activity_id, start_t, end_t, elapsed_s, distance_m, "
                "avg_power, avg_hr, avg_cadence, avg_speed, rank) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (sid, e["activity_id"], e["start_t"], e["end_t"], e["elapsed_s"], e["distance_m"],
                 e["avg_power"], e["avg_hr"], e["avg_cadence"], e["avg_speed"], rank))
        total += len(efforts)
    # Same name twice (e.g. two climbs on one road): add the length to tell them apart.
    dupes = con.execute("SELECT name FROM segments GROUP BY name HAVING count(*) > 1").fetchall()
    for (name,) in dupes:
        con.execute("UPDATE segments SET name = name || ' (' || printf('%.1f', distance_m / 1000.0) || ' km)' "
                    "WHERE name = ?", (name,))
    con.commit()
    n = con.execute("SELECT count(*) FROM segments").fetchone()[0]
    print(f"segments: {n} segments, {total} efforts")
