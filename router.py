"""The bike router for the Plan page, run on this Mac: BRouter (https://github.com/abrensch/brouter),
the same router brouter.de runs, so routes come back in a fraction of a second.

Nothing is downloaded until you route somewhere. The first route sets up Java and BRouter
(~190 MB, in ~/Library/Application Support/Ridelog/brouter), and the map data comes in 5° squares
(30-120 MB each), fetched the first time you route in that square. Until a download finishes,
the Plan page uses brouter.de. Squares are re-fetched after REFRESH_DAYS (OpenStreetMap changes)
and deleted after UNUSED_DAYS without a route in them.
"""
import json
import math
import os
import shutil
import socket
import subprocess
import tarfile
import tempfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

DIR = Path("~/Library/Application Support/Ridelog/brouter").expanduser()
JRE, JAR, PROFILES, SEGMENTS = DIR / "jre", DIR / "brouter.jar", DIR / "profiles2", DIR / "segments4"
USED = DIR / "last-used.json"          # square -> when a route last used it
PORT = 17777
REFRESH_DAYS = 30
UNUSED_DAYS = 60

JRE_URL = "https://api.adoptium.net/v3/binary/latest/21/ga/mac/{arch}/jre/hotspot/normal/eclipse"
BROUTER_VERSION = "1.7.11"
BROUTER_URL = f"https://github.com/abrensch/brouter/releases/download/v{BROUTER_VERSION}/brouter-{BROUTER_VERSION}.zip"
SEGMENT_URL = "https://brouter.de/brouter/segments4/{name}.rd5"
UA = {"User-Agent": "Rides/1.0 (personal route planner)"}

_lock = threading.Lock()
_busy = set()          # downloads in progress
_proc = None
_status = ""


def _fetch(url, dest):
    """Download url to dest (atomically: a half-finished download never looks finished)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r, open(part, "wb") as f:
        shutil.copyfileobj(r, f, 1 << 20)
    part.replace(dest)


def _setup():
    """Java and BRouter, once."""
    global _status
    if not (JRE / "bin" / "java").exists():
        _status = "Setting up the router (downloading Java, about 50 MB)…"
        arch = "aarch64" if os.uname().machine == "arm64" else "x64"
        with tempfile.TemporaryDirectory() as tmp:
            tgz = Path(tmp) / "jre.tar.gz"
            _fetch(JRE_URL.format(arch=arch), tgz)
            with tarfile.open(tgz) as t:
                t.extractall(tmp, filter="data")
            home = next(Path(tmp).glob("*/Contents/Home"))   # jdk-21…-jre/Contents/Home
            if JRE.exists():
                shutil.rmtree(JRE)
            shutil.move(str(home), JRE)
    if not JAR.exists():
        _status = "Setting up the router (downloading BRouter)…"
        with tempfile.TemporaryDirectory() as tmp:
            z = Path(tmp) / "brouter.zip"
            _fetch(BROUTER_URL, z)
            with zipfile.ZipFile(z) as zf:
                for n in zf.namelist():
                    if n.endswith("-all.jar"):
                        (DIR / "brouter.part").write_bytes(zf.read(n))
                    elif "/profiles2/" in n and not n.endswith("/"):
                        PROFILES.mkdir(parents=True, exist_ok=True)
                        (PROFILES / Path(n).name).write_bytes(zf.read(n))
            (DIR / "brouter.part").replace(JAR)
    _status = ""


def squares(lonlats):
    """The 5° map squares a route between these points needs (all squares in their bounding box)."""
    lons, lats = [p[0] for p in lonlats], [p[1] for p in lonlats]
    out = []
    for x in range(math.floor(min(lons) / 5) * 5, math.floor(max(lons) / 5) * 5 + 1, 5):
        for y in range(math.floor(min(lats) / 5) * 5, math.floor(max(lats) / 5) * 5 + 1, 5):
            out.append(f"{'W' if x < 0 else 'E'}{abs(x)}_{'S' if y < 0 else 'N'}{abs(y)}")
    return out


def _used():
    try:
        return json.loads(USED.read_text())
    except (OSError, ValueError):
        return {}


def _get_square(name):
    global _status
    try:
        _status = f"Downloading map data for this area ({name})…"
        _fetch(SEGMENT_URL.format(name=name), SEGMENTS / f"{name}.rd5")
        _restart()   # the router reads its squares when it starts
    except Exception as e:
        print(f"router: couldn't download {name}: {e}")
    finally:
        _busy.discard(name)
        _status = ""


def _in_background(key, fn):
    with _lock:
        if key in _busy:
            return
        _busy.add(key)
    threading.Thread(target=fn, daemon=True).start()


def _port_open():
    with socket.socket() as s:
        s.settimeout(0.2)
        return s.connect_ex(("127.0.0.1", PORT)) == 0


def _start():
    global _proc
    if _proc and _proc.poll() is None:
        return
    if _port_open():   # left running by an earlier app session: use it
        return
    _proc = subprocess.Popen(
        [str(JRE / "bin" / "java"), "-Xmx512m", "-cp", str(JAR), "btools.server.RouteServer",
         str(SEGMENTS), str(PROFILES), str(PROFILES), str(PORT), "4", "127.0.0.1"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        if _port_open():
            return
        time.sleep(0.1)


def _restart():
    stop()
    if _port_open():   # one from an earlier session that we didn't start: ask it to go
        subprocess.run(["pkill", "-f", f"btools.server.RouteServer.*{PORT}"])
        time.sleep(0.5)
    _start()


def stop():
    global _proc
    if _proc and _proc.poll() is None:
        _proc.terminate()
        try:
            _proc.wait(5)
        except subprocess.TimeoutExpired:
            _proc.kill()
    _proc = None


def tidy():
    """Delete squares no route has used for UNUSED_DAYS, and half-finished downloads."""
    used, now = _used(), time.time()
    for f in SEGMENTS.glob("*"):
        if f.suffix == ".part" or now - used.get(f.stem, f.stat().st_mtime) > UNUSED_DAYS * 86400:
            f.unlink(missing_ok=True)
            used.pop(f.stem, None)
    if USED.parent.exists():
        USED.write_text(json.dumps(used))


def route(query, lonlats):
    """BRouter's GeoJSON for the query (brouter.de's parameters), or None while the router or the
    map data for these points is still on its way (the page then asks brouter.de)."""
    if not (JRE / "bin" / "java").exists() or not JAR.exists():
        def go():
            global _status
            try:
                _setup()
            except Exception as e:
                print(f"router: setup failed: {e}")
                _status = ""
            finally:
                _busy.discard("setup")
        _in_background("setup", go)
        return None
    need = squares(lonlats)
    used, now, missing = _used(), time.time(), False
    for name in need:
        f = SEGMENTS / f"{name}.rd5"
        if not f.exists():
            missing = True
            _in_background(name, lambda n=name: _get_square(n))
        elif now - f.stat().st_mtime > REFRESH_DAYS * 86400:
            _in_background(name, lambda n=name: _get_square(n))   # use the old copy meanwhile
        used[name] = now
    DIR.mkdir(parents=True, exist_ok=True)
    USED.write_text(json.dumps(used))
    if missing:
        return None
    _start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/brouter?{query}", timeout=30) as r:
            return r.read().decode()
    except Exception as e:
        print(f"router: local route failed ({e})")
        return None


def status():
    return _status
