"""Where Rides keeps its data (shared by every module, so one setting moves all of it)."""
import os
from pathlib import Path

# Your rides: one flat folder of original .fit files (point it at iCloud Drive to keep a copy there).
FIT_DIR = Path(os.environ.get("RIDES_FIT_DIR", "~/Documents/Rides")).expanduser()
# Rebuildable app data: the database, titles, place names, map tiles, Peloton data, the router.
APP_DIR = Path(os.environ.get("RIDES_APP_DIR", "~/Library/Application Support/Rides")).expanduser()

# Before it was called Rides, the app kept its data in Application Support/Ridelog: move it over once.
_OLD = Path("~/Library/Application Support/Ridelog").expanduser()
if "RIDES_APP_DIR" not in os.environ and _OLD.is_dir() and not APP_DIR.exists():
    _OLD.rename(APP_DIR)
