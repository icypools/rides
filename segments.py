"""Segments: auto-detected climbs and sprints on repeated routes, plus named segments
from segments.json. Everything here is recomputed from the records table, so
`ride.py rebuild-segments` can be run at any time.
"""
import json
import re
import math
from pathlib import Path

from paths import SYNC_DIR

import numpy as np

SEGMENTS_FILE = Path(__file__).resolve().parent / "segments.json"

EARTH_R = 6_371_000.0

# Detection thresholds
GRID_M = 25            # resample step along the route for climb detection
CLIMB_MIN_GAIN = 30    # m
CLIMB_MIN_LEN = 400    # m
CLIMB_MIN_GRADE = 3.0  # %
LONG_CLIMB_GRADE = 1.5  # %: a gentler climb still counts when it gains at least
LONG_CLIMB_GAIN = 50    # m: ... this much: it stands out on the elevation profile
KICK_MIN_LEN = 200     # m: short steep pitches ("kicks") are climbs too
KICK_MAX_LEN = 1200    # m
KICK_MIN_GAIN = 15     # m
KICK_MIN_GRADE = 6.0   # % average
KICK_EDGE_GRADE = 4.0  # % over 100 m: where a kick starts and ends
KICK_CORE_EXTRA = 2.5  # %: a part this much steeper than its kick is a kick of its own
SPRINT_LEN = 400       # m
SPRINT_MAX_GRADE = 1.5  # %
SPRINT_SPEEDUP = 1.25  # sprint avg speed vs ride avg moving speed
CLUSTER_R = 80         # m: candidate starts/ends this close are the same segment
MIN_RIDES = 2          # a route must repeat to become a segment
MIN_SPRINT_RIDES = 3   # ... and a sprint must have been the ride's sprint at least this often
BIG_CLIMB_GAIN = 100   # ... except a big climb (this many metres up) is a segment after one ride,
BIG_KICK_GAIN = 50     # ... and so is a steep pitch gaining this much (the big climb's steep parts)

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
        self.alt, self.power, self.hr, self.cad = (np.asarray(v, float) for v in (alt, power, hr, cad))
        k = math.cos(math.radians(float(np.mean(self.lat))))
        dy = np.diff(self.lat) * (math.pi / 180) * EARTH_R
        dx = np.diff(self.lon) * (math.pi / 180) * EARTH_R * k
        step = np.hypot(dx, dy)
        step[step > 500] = 0  # GPS jumps / teleports in Zwift
        self.d = np.concatenate([[0.0], np.cumsum(step)])
        self.bbox = (self.lat.min(), self.lat.max(), self.lon.min(), self.lon.max())


def load_tracks(con, aids=None):
    """Every ride with GPS (or only the rides `aids`) as a Track."""
    worlds = dict(con.execute("SELECT id, world FROM activities"))
    only = f"AND activity_id IN ({','.join(str(int(a)) for a in aids)})" if aids is not None else ""
    rows = con.execute(
        "SELECT activity_id, t, lat_e6/1e6, lon_e6/1e6, alt_dm/10.0, power, hr, cadence FROM records "
        f"WHERE lat_e6 IS NOT NULL {only} ORDER BY activity_id, t").fetchall()
    if not rows:
        return []
    a = np.array(rows, dtype=float)   # NULL becomes NaN
    ids, first = np.unique(a[:, 0], return_index=True)
    tracks = []
    for aid, i, j in zip(ids, first, list(first[1:]) + [len(a)]):
        if j - i > 10:
            tracks.append(Track(int(aid), worlds.get(int(aid)), *a[i:j, 1:].T))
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
        tol = min(30.0, max(10.0, 0.25 * gain))   # a dip this deep ends the climb; shallower ones are part of it
        if alt[peak] - alt[j] > tol or j == len(alt) - 1:
            a, b = trim_flat(alt, i0, peak)
            length, gain = (b - a) * GRID_M, alt[b] - alt[a]
            grade = 100 * gain / length if length else 0
            if length and gain >= CLIMB_MIN_GAIN and length >= CLIMB_MIN_LEN and (
                    grade >= CLIMB_MIN_GRADE or (grade >= LONG_CLIMB_GRADE and gain >= LONG_CLIMB_GAIN)):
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


def steep_core(alt, a, b, grade):
    """The longest stretch of at least KICK_MIN_LEN inside alt[a..b] averaging `grade`% or more."""
    best = None
    n = int(KICK_MIN_LEN // GRID_M)
    for i in range(a, b - n + 1):
        for j in range(b, i + n - 1, -1):
            if 100 * (alt[j] - alt[i]) / ((j - i) * GRID_M) >= grade:
                if best is None or j - i > best[1] - best[0]:
                    best = (i, j)
                break
    return best if best and best != (a, b) else None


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
            # A long kick with a much steeper bit inside (say 770 m at 7%, with 300 m at 10% in it):
            # the steep bit is a kick of its own.
            core = steep_core(alt, a, b, 100 * gain / length + KICK_CORE_EXTRA)
            if core:
                out.append(("climb", grid[core[0]], grid[core[1]]))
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


def gain_m(c):
    a = c["tr"].alt[c["i0"]:c["i1"] + 1]
    return float(np.nanmax(a) - np.nanmin(a)) if np.isfinite(a).any() else 0.0


def big(c):
    """A climb big enough to be a segment even if you've only ridden it once."""
    if c["kind"] != "climb" or c["world"] != "outdoor":
        return False
    g = gain_m(c)
    return g >= BIG_CLIMB_GAIN or (g >= BIG_KICK_GAIN and 100 * g / c["length"] >= KICK_MIN_GRADE)


def ridden_index(tracks, cell=0.001):
    """Grid of where every outdoor ride went: cell -> {ride: [distance along the ride (m), ...]}."""
    idx = {}
    for tr in tracks:
        if tr.world != "outdoor":
            continue
        for la, lo, d in zip(tr.lat[::3], tr.lon[::3], tr.d[::3]):
            idx.setdefault((round(la / cell), round(lo / cell)), {}).setdefault(tr.aid, []).append(d)
    return idx


def rides_through(c, idx, cell=0.001):
    """Rides that pass the candidate's start and then its end, about its length apart (a coarse
    first look: the segment's real efforts are matched properly later)."""
    def near(p):
        ky, kx = round(p[0] / cell), round(p[1] / cell)
        out = {}
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                for aid, ds in idx.get((ky + dy, kx + dx), {}).items():
                    out.setdefault(aid, []).extend(ds)
        return out
    a, b = near(c["start"]), near(c["end"])
    L = c["length"]
    return {aid for aid in a.keys() & b.keys()
            if any(0.75 * L <= d1 - d0 <= 1.3 * L for d0 in a[aid] for d1 in b[aid])}


def cluster(cands, idx=None):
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
    need = lambda cl: MIN_SPRINT_RIDES if cl[0]["kind"] == "sprint" else 1 if big(cl[0]) else MIN_RIDES
    # A climb or descent counts once you've ridden it twice, even when each ride's own detection put
    # its start and end somewhere else (long gentle climbs never start at the same spot twice).
    def ridden(cl):
        rides = {c["aid"] for c in cl}
        if len(rides) >= need(cl):
            return True
        c = cl[0]
        return idx is not None and c["kind"] in ("climb", "descent") and c["world"] == "outdoor" \
            and len(rides | rides_through(c, idx)) >= MIN_RIDES
    return [cl for cl in clusters if ridden(cl)]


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
    m = R / 111000 * 2   # degrees: well over R either way
    if (pa[:, 0].max() < pb[:, 0].min() - m or pb[:, 0].max() < pa[:, 0].min() - m
            or pa[:, 1].max() < pb[:, 1].min() - m * 2 or pb[:, 1].max() < pa[:, 1].min() - m * 2):
        return 0.0   # nowhere near each other
    # For each point of a: the closest point of b, if within R (all pairs at once).
    k = math.cos(math.radians(float(pa[0, 0])))
    dy = (pa[:, None, 0] - pb[None, :, 0]) * (math.pi / 180) * EARTH_R
    dx = (pa[:, None, 1] - pb[None, :, 1]) * (math.pi / 180) * EARTH_R * k
    d = np.hypot(dx, dy)
    ia = d.argmin(axis=1)
    hit = d[np.arange(len(pa)), ia] < R
    ia = np.where(hit, ia, -1)
    if hit.sum() < 2 or (np.diff(ia[hit]) > 0).mean() < 0.5:   # not shared, or ridden the other way
        return 0.0
    shared = hit.mean() * a["distance_m"]
    return shared / max(a["distance_m"], b["distance_m"])


def is_kick(seg):
    """A short steep pitch (up or down): kept as its own segment even inside a longer one."""
    g = seg.get("avg_grade")
    return seg["kind"] in ("climb", "descent") and g is not None and abs(g) >= KICK_MIN_GRADE - 0.5 \
        and seg["distance_m"] <= KICK_MAX_LEN


def steeper(a, k):
    """a is a kick clearly steeper than the climb (or descent) k it sits in."""
    return is_kick(a) and abs(a["avg_grade"] or 0) >= abs(k.get("avg_grade") or 0) + 2


def shared_m(a, b):
    """Metres of a's route that b also covers, in the same direction."""
    return overlap(a, b) * max(a["distance_m"], b["distance_m"])


def prune(segs):
    """One segment per stretch of road. Named segments always stay. An auto segment is dropped when
    it is the same stretch as one already kept (80%+ either way), most (60%+) of a longer climb, a
    kick inside a climb that is no steeper than the climb, the same
    climb plus some lead-in road, or half-overlaps a busier segment of the same sort without either
    containing the other. A shorter climb inside a longer one stays, as its sub-segment. None of
    that applies when several of its rides never rode the other segment.
    The busiest go first.
    Returns (kept, [(dropped, reason)])."""
    kept = [s for s in segs if s["origin"] != "auto"]
    removed = []
    autos = sorted((s for s in segs if s["origin"] == "auto"), key=lambda s: (-len(s["rides"]), -s["distance_m"]))
    for a in autos:
        why = None
        for k in kept:
            if k["world"] != a["world"] or k["kind"] != a["kind"]:
                continue
            # k only stands in for a if you rode k on a's rides: rides that took a but missed k
            # (they joined the road partway, or turned off before k's end) keep a.
            # (The same stretch with slightly different ends is still one segment.)
            sh = shared_m(a, k)
            if not sh:
                continue
            inside, cover = sh / a["distance_m"], sh / k["distance_m"]
            missed = a["rides"] - k["rides"]
            if inside >= 0.8 and cover >= 0.8:
                why = f"same stretch as {k['name']}"
            elif len(missed) >= MIN_RIDES and len(missed) >= 0.3 * len(a["rides"]):
                continue
            elif inside >= 0.8:                                   # a is a piece of k
                if steeper(a, k):
                    a.setdefault("inside", []).append(id(k))
                elif k["origin"] != "auto" and k["world"] != "outdoor":
                    why = f"part of {k['name']}"                  # Zwift's own climbs: no pieces
                elif cover >= 0.6:
                    why = f"most of {k['name']}"
                elif is_kick(a):
                    why = f"part of {k['name']}"                  # a kick no steeper than its climb
                # otherwise a climb of its own inside a longer one: kept, as a sub-segment
            elif cover >= 0.8:                                    # k is a piece of a
                if k["distance_m"] >= 0.5 * a["distance_m"] and len(a["rides"] - k["rides"]) < 2:
                    why = f"{k['name']} with extra road"
            elif sh / min(a["distance_m"], k["distance_m"]) >= 0.5:
                why = f"overlaps {k['name']}"
            if why:
                break
        if why:
            removed.append((a, why))
        else:
            kept.append(a)
    # At most the two steepest kicks inside any one climb: a climb that is steep all the way
    # (one kick after another) is just a steep climb.
    by_parent = {}
    for a in kept:
        for pid in a.get("inside", []):
            by_parent.setdefault(pid, []).append(a)
    names = {id(k): k["name"] for k in kept}
    drop = {}
    for pid, kicks in by_parent.items():
        for a in sorted(kicks, key=lambda a: -abs(a["avg_grade"]))[2:]:
            drop[id(a)] = (a, f"third or later kick in {names.get(pid, 'a climb')}")
    removed += list(drop.values())
    return [a for a in kept if id(a) not in drop], removed


def check_overlaps(con):
    """Report pairs of segments that still share most of their road ."""
    rows = con.execute("SELECT id, name, kind, world, distance_m, avg_grade, polyline FROM segments").fetchall()
    segs = [dict(id=r[0], name=r[1], kind=r[2], world=r[3], distance_m=r[4], avg_grade=r[5], polyline=json.loads(r[6]))
            for r in rows]
    out = []
    for i, a in enumerate(segs):
        for b in segs[i + 1:]:
            if a["world"] != b["world"] or a["kind"] != b["kind"]:
                continue
            if "Climb Portal" in a["name"] and "Climb Portal" in b["name"]:
                continue   # same portal climb at another elevation %: different gradient, on purpose
            sh = shared_m(a, b)
            if not sh:
                continue
            if sh / max(a["distance_m"], b["distance_m"]) >= 0.8:
                out.append((a["name"], b["name"], "same stretch"))
    return out


def part_of_named(seg, named):
    """An auto segment that is a piece of a named Zwift climb is called after it:
    "Epic KOM · steep 0.8 km" for a kick, "Ventoux KOM, top 10.0 km" for a longer piece."""
    if seg["kind"] != "climb" or seg["world"] == "outdoor":   # outdoors the road names already say where
        return None
    for o in named:
        if o["world"] != seg["world"] or o["distance_m"] <= seg["distance_m"]:
            continue
        if shared_m(seg, o) / seg["distance_m"] < 0.8:
            continue
        km = f"{seg['distance_m'] / 1000:.1f} km"
        if is_kick(seg):
            return f"{o['name']} · steep {km} at {abs(seg['avg_grade']):.1f}%"
        if dist_m(*seg["end"], *o["end"]) < 300:
            where = f"top {km}"
        elif dist_m(*seg["start"], *o["start"]) < 300:
            where = f"first {km}"
        else:
            where = f"middle {km}"
        return f"{o['name']}, {where}"
    return None


def classify(detected, grade):
    """Label by what the road actually does: never call a downhill a climb."""
    if grade is None:
        return detected
    if detected == "sprint" and -3 < grade < 2:
        return "sprint"            # a sprint on a slight downhill is still a sprint
    if grade >= LONG_CLIMB_GRADE:
        return "climb"
    if grade <= -1:
        return "descent"
    return "sprint" if detected == "sprint" else "flat"


def gain_net(a, k=5):
    """(gain, net) in metres of altitudes a, smoothed over k points."""
    k = min(k, len(a))
    sm = np.convolve(np.pad(a, (k // 2, k - 1 - k // 2), mode="edge"), np.ones(k) / k, mode="valid")
    return float(np.clip(np.diff(sm), 0, None).sum()), float(sm[-1] - sm[0])


def seg_from(tr, i0, i1, kind, origin, name=None):
    alts = tr.alt[i0:i1 + 1]
    gain = net = None
    if not np.isnan(alts).all():
        gain, net = gain_net(alts[~np.isnan(alts)])
    length = float(tr.d[i1] - tr.d[i0])
    grade = 100 * net / length if net is not None and length else None
    if origin == "auto":
        kind = classify(kind, grade)
    seg = dict(kind=kind, origin=origin, world=tr.world,
               start=(float(tr.lat[i0]), float(tr.lon[i0])), end=(float(tr.lat[i1]), float(tr.lon[i1])),
               distance_m=length, elev_gain_m=gain, avg_grade=grade, polyline=polyline_of(tr, i0, i1))
    seg["name"] = name or auto_name(seg)
    return seg


def effort_alt(tr, e, k=5):
    """(gain, net) in metres over one effort, from that ride's own (smoothed) altitude."""
    i0, i1 = int(np.searchsorted(tr.t, e["start_t"])), int(np.searchsorted(tr.t, e["end_t"]))
    a = tr.alt[i0:i1 + 1]
    a = a[~np.isnan(a)]
    return gain_net(a, k) if len(a) >= 3 else None


def consensus(seg, efforts, by_aid):
    """Set the segment's gain and grade to the median over all its efforts, so one ride with bad
    altitude (a barometer still settling at the start of a ride, say) can't skew them."""
    vals = [(*v, e["distance_m"]) for e in efforts
            if e["distance_m"] and (v := effort_alt(by_aid[e["activity_id"]], e))]
    if not vals:
        return
    # Distance, gain and grade all from the efforts themselves, so the header matches the profile.
    seg["distance_m"] = float(np.median([d for _, _, d in vals]))
    seg["elev_gain_m"] = float(np.median([g for g, _, _ in vals]))
    seg["avg_grade"] = float(np.median([100 * n / d for _, n, d in vals]))


def auto_name(seg):
    """Fallback name; rebuild() replaces it with a place-based one when it can."""
    where = "" if seg["world"] == "outdoor" else seg["world"].replace("-", " ").title() + " "
    return f"{where}{seg['kind']} {seg['distance_m'] / 1000:.1f} km".strip().capitalize()


def place_name(seg, efforts, titles, lookup):
    """Outdoors: road (and town) from OpenStreetMap. Zwift: the route you usually ride it on."""
    kind = seg["kind"]
    if seg["world"] != "outdoor":
        import collections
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
MY_SEGMENTS_FILE = SYNC_DIR / "my-segments.json"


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
    # Start and end at the points nearest the given coordinates, as match() does for efforts;
    # the first point inside each radius would cut up to a radius off both ends.
    ds = dist_vec(tr.lat, tr.lon, *s)
    de = dist_vec(tr.lat, tr.lon, *e)
    a = i0
    while a > 0 and ds[a - 1] < r: a -= 1
    b = i0
    while b + 1 < i1 and ds[b + 1] < r: b += 1
    i0 = a + int(np.argmin(ds[a:b + 1]))
    b = i1
    while b + 1 < len(de) and de[b + 1] < r: b += 1
    i1 = i1 + int(np.argmin(de[i1:b + 1]))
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
        seg["titled"] = done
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
    near = ds < R
    if not near.any():
        return []
    de = dist_vec(tr.lat, tr.lon, *seg["end"])
    if de.min() >= R:
        return []
    poly = np.array(seg["polyline"])
    checks = poly[np.linspace(1, len(poly) - 2, min(8, max(len(poly) - 2, 1))).astype(int)] if len(poly) > 2 else poly
    efforts, n, done = [], len(ds), -1
    # Each stretch of the ride near the segment's start (runs of `near`) is a possible effort.
    at = np.flatnonzero(near)
    cut = np.flatnonzero(np.diff(at) > 1)
    for i, j in zip(np.concatenate([[at[0]], at[cut + 1]]), np.concatenate([at[cut], [at[-1]]]) + 1):
        i, j = int(i), int(j)
        if j <= done:
            continue   # inside the effort just found
        i = max(i, done)
        s = i + int(np.argmin(ds[i:j]))
        lo = int(np.searchsorted(tr.d, tr.d[s] + 0.85 * L))
        hi = int(np.searchsorted(tr.d, tr.d[s] + 1.2 * L + 2 * R))
        if lo < n:
            win = de[lo:hi + 1]
            e = lo + int(np.argmin(win))
            if de[e] < R:
                seg_lat, seg_lon = tr.lat[s:e + 1], tr.lon[s:e + 1]
                dists = [dist_vec(seg_lat, seg_lon, la, lo_) for la, lo_ in checks]
                order = [int(np.argmin(dv)) for dv in dists]
                # every checkpoint passed, in the segment's direction (not the road ridden the other way)
                g = seg.get("avg_grade")
                rise = tr.alt[e] - tr.alt[s]
                wrong_way = g is not None and abs(g) >= 2 and not np.isnan(rise) and rise * g < 0
                if not wrong_way and all(dv.min() < 2.5 * R for dv in dists) and all(a <= b for a, b in zip(order, order[1:])):
                    efforts.append(effort(tr, s, e))
                    done = e + 1
    return efforts


def add_efforts(con, aids):
    """Quick update after an import: efforts of the rides `aids` on the segments already there,
    with ranks redone. New segments those rides make only appear at the next full rebuild."""
    tracks = load_tracks(con, aids)
    rows = con.execute("SELECT id, world, start_lat, start_lon, end_lat, end_lon, distance_m, avg_grade, polyline "
                       "FROM segments").fetchall()
    touched = set()
    for sid, world, la0, lo0, la1, lo1, dist, grade, poly in rows:
        seg = dict(world=world, start=(la0, lo0), end=(la1, lo1), distance_m=dist, avg_grade=grade,
                   polyline=json.loads(poly))
        for tr in tracks:
            if tr.world != world:
                continue
            for e in match(seg, tr):
                con.execute("INSERT INTO segment_efforts (segment_id, activity_id, start_t, end_t, elapsed_s, distance_m, "
                            "avg_power, avg_hr, avg_cadence, avg_speed) VALUES (?,?,?,?,?,?,?,?,?,?)",
                            (sid, e["activity_id"], e["start_t"], e["end_t"], e["elapsed_s"], e["distance_m"],
                             e["avg_power"], e["avg_hr"], e["avg_cadence"], e["avg_speed"]))
                touched.add(sid)
    for sid in touched:
        ids = [r[0] for r in con.execute("SELECT rowid FROM segment_efforts WHERE segment_id = ? ORDER BY elapsed_s", (sid,))]
        con.executemany("UPDATE segment_efforts SET rank = ? WHERE rowid = ?", [(i, rid) for i, rid in enumerate(ids, 1)])
        con.execute("UPDATE segments SET effort_count = ? WHERE id = ?", (len(ids), sid))
    con.commit()
    return len(touched)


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
    clusters = cluster(cands, ridden_index(tracks))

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
        seg["big"] = big(rep)
        dup_r = 250
        if any(dist_m(*h["start"], *seg["start"]) < 150 and dist_m(*h["end"], *seg["end"]) < 150 for h in hidden):
            continue
        if any(o["kind"] in (seg["kind"], "custom") and o["world"] == seg["world"]
               and dist_m(*o["start"], *seg["start"]) < (150 if o in named else dup_r)
               and dist_m(*o["end"], *seg["end"]) < (150 if o in named else dup_r) for o in segs):
            continue
        # Nothing extra on Climb Portal climbs: each is one segment.
        if any(o.get("portal") and o["world"] == seg["world"] and shared_m(seg, o) >= 0.5 * seg["distance_m"] for o in named):
            continue
        segs.append(seg)

    by_world, by_aid = {}, {tr.aid: tr for tr in tracks}
    for tr in tracks:
        by_world.setdefault(tr.world, []).append(tr)
    found = []
    for seg in segs:
        if seg.get("portal"):
            # Rides titled with this climb, plus any other portal ride that went on to ride it
            # (but not the same climb at another elevation %, which has its own segment).
            # Every time up it in a ride titled with it (laps count); a ride from another world, where
            # the portal road sits elsewhere, counts its one climb to the top.
            same = seg["name"].split(" · ")[0].split(" at ")[0]
            efforts = []
            for t, a, b in seg["titled"]:
                laps = match(seg, t) if t.world == seg["world"] else []
                efforts += laps or [effort(t, a, b)]
            efforts += [e for tr in by_world.get(seg["world"], [])
                        if not (PORTAL_RE.match(titles.get(tr.aid) or "") or [None, ""])[1].strip() == same
                        for e in match(seg, tr)]
        else:
            efforts = [e for tr in by_world.get(seg["world"], []) for e in match(seg, tr)]
        if seg["origin"] == "auto" and len({e["activity_id"] for e in efforts}) < (1 if seg.get("big") else MIN_RIDES):
            continue
        if seg["origin"] == "auto" and seg["kind"] == "sprint" and seg["world"] != "outdoor":
            continue   # Zwift's own sprints (segments.json) are the sprints there
        # Auto segments only ever ridden inside Climb Portal rides are bits of portal climbs or the
        # shared road to the portal: the climb's own segment covers that.
        if seg["origin"] == "auto" and efforts and all(PORTAL_RE.match(titles.get(e["activity_id"]) or "") for e in efforts):
            continue
        seg["effs"], seg["rides"] = efforts, {e["activity_id"] for e in efforts}
        consensus(seg, efforts, by_aid)
        if seg["origin"] == "auto" and seg["kind"] in ("climb", "descent"):
            # Only there because one ride's altitude was off: by the median it's not a climb.
            if classify(seg["kind"], seg["avg_grade"]) != seg["kind"] or abs(seg["avg_grade"] or 0) * seg["distance_m"] / 100 < 10:
                print(f"segments: dropped {seg['world']} {seg['kind']} {seg['distance_m'] / 1000:.1f} km "
                      f"({len(seg['rides'])} rides): too gentle once every ride's altitude is counted "
                      f"(median {seg['avg_grade']:.1f}%, {abs(seg['avg_grade'] or 0) * seg['distance_m'] / 100:.0f} m up or down)")
                continue
            seg["kind"] = classify(seg["kind"], seg["avg_grade"])
        elif seg["origin"] == "auto":
            seg["kind"] = classify(seg["kind"], seg["avg_grade"])   # e.g. a "sprint" that's really a descent
        found.append(seg)

    kept, removed = prune(found)
    for seg, why in removed:
        print(f"segments: dropped {seg['world']} {seg['kind']} {seg['distance_m'] / 1000:.1f} km ({len(seg['rides'])} rides): {why}")

    for seg in kept:
        if seg["origin"] == "auto":
            seg["name"] = part_of_named(seg, named) or place_name(seg, seg["effs"], titles, lookup) or seg["name"]
    # Everything is worked out: now swap the tables in one short write.
    con.execute("DELETE FROM segment_efforts")
    con.execute("DELETE FROM segments")
    total = 0
    for seg in kept:
        efforts = seg["effs"]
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
    for a_name, b_name, why in check_overlaps(con):
        print(f"segments: CHECK overlap: {a_name} / {b_name} ({why})")
    # Same name twice (e.g. two climbs on one road): add the length to tell them apart.
    dupes = con.execute("SELECT name FROM segments GROUP BY name HAVING count(*) > 1").fetchall()
    for (name,) in dupes:
        con.execute("UPDATE segments SET name = name || ' (' || printf('%.1f', distance_m / 1000.0) || ' km)' "
                    "WHERE name = ?", (name,))
    # Still the same (same road, same length): number them in the order you ride them.
    for (name,) in con.execute("SELECT name FROM segments GROUP BY name HAVING count(*) > 1").fetchall():
        ids = [r[0] for r in con.execute("SELECT id FROM segments WHERE name = ? ORDER BY start_lat, start_lon", (name,))]
        for i, sid in enumerate(ids, 1):
            con.execute("UPDATE segments SET name = name || ' #' || ? WHERE id = ?", (i, sid))
    con.commit()
    n = con.execute("SELECT count(*) FROM segments").fetchone()[0]
    print(f"segments: {n} segments, {total} efforts")
