"""Where Rides keeps its data (shared by every module, so one setting moves all of it)."""
import os
from pathlib import Path

# Your rides and everything else the database is built from, in iCloud Drive › Rides (or
# RIDES_SYNC_DIR): plain files only, never the live database, so iCloud keeps them safe and can't
# corrupt anything. The database can be rebuilt from this folder at any time (ride.py rebuild).
_ICLOUD = Path("~/Library/Mobile Documents/com~apple~CloudDocs").expanduser()
SYNC_DIR = Path(os.environ.get("RIDES_SYNC_DIR") or (_ICLOUD / "Rides" if _ICLOUD.is_dir() else "~/Documents/Rides")).expanduser()
FIT_DIR = SYNC_DIR / "Activities"   # original .fit files (Garmin, Zwift, imports), one per ride
PELOTON_DIR = FIT_DIR / "Peloton"   # Peloton's workouts CSV and each class's second-by-second data
ROUTES_DIR = SYNC_DIR / "Routes"    # routes made on the Plan page, as GPX
# On this Mac only: the database (rebuildable), map tiles, place names, the planner's router.
APP_DIR = Path(os.environ.get("RIDES_APP_DIR", "~/Library/Application Support/Rides")).expanduser()

# Before it was called Rides, the app kept its data in Application Support/Ridelog: move it over once.
_OLD = Path("~/Library/Application Support/Ridelog").expanduser()
if "RIDES_APP_DIR" not in os.environ and _OLD.is_dir() and not APP_DIR.exists():
    _OLD.rename(APP_DIR)


def write_atomic(path, data):
    """Write a file in one step (a temp name, then a rename), so iCloud never uploads half of it."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    if isinstance(data, str):
        tmp.write_text(data)
    else:
        tmp.write_bytes(data)
    os.replace(tmp, path)
