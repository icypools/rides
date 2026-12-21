"""Pull new activities from Garmin Connect's Personal API as original .fit files.

Key: create one at https://connect.garmin.com/app/settings/personalApiToken (valid up to
one year; Garmin emails a week before it expires). Put it in the environment variable
GARMIN_PERSONAL_API_KEY or in ~/.config/garmin/connect-personal-api-key (the same place
Garmin's own Python client reads it from).

Endpoints follow Garmin's official client, github.com/garmin/connect-personal-api-python.
"""
import io
import json
import os
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

BASE = "https://personal.connectapi.garmin.com"
KEY_FILE = Path.home() / ".config" / "garmin" / "connect-personal-api-key"
KEY_PAGE = "https://connect.garmin.com/app/settings/personalApiToken"
PAGE = 20


class GarminError(Exception):
    def __init__(self, msg, expired=False):
        super().__init__(msg)
        self.expired = expired   # the key was refused: it expired or was revoked


EXPIRES_FILE = KEY_FILE.with_name(KEY_FILE.name + ".expires")
KEY_LIFE_DAYS = 365   # Garmin keys last up to a year


def _fingerprint(key):
    import hashlib
    return hashlib.sha256(key.encode()).hexdigest()[:12]


def key_expiry():
    """When the saved key expires, as a date. Garmin's API doesn't say, so it is recorded the first
    time a key is seen: a year from the day it was saved (edit the date in EXPIRES_FILE if you
    picked a shorter time on Garmin's page). A new key gets a new date."""
    import datetime
    key = api_key()
    fp = _fingerprint(key)
    if EXPIRES_FILE.exists():
        try:
            d = json.loads(EXPIRES_FILE.read_text())
            if d.get("key") == fp:
                return datetime.date.fromisoformat(d["expires"])
        except (ValueError, KeyError):
            pass
    saved = datetime.date.fromtimestamp(KEY_FILE.stat().st_mtime) if KEY_FILE.exists() else datetime.date.today()
    return _record_expiry(fp, saved + datetime.timedelta(days=KEY_LIFE_DAYS))


def _record_expiry(fp, when):
    EXPIRES_FILE.parent.mkdir(parents=True, exist_ok=True)
    EXPIRES_FILE.write_text(json.dumps({"expires": when.isoformat(), "key": fp}) + "\n")
    return when


def save_key(key):
    """Check a new key with Garmin, then save it (readable only by you) with a fresh expiry date."""
    import datetime
    key = key.strip()
    token(key)   # raises GarminError if Garmin refuses it
    KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    KEY_FILE.write_text(key + "\n")
    KEY_FILE.chmod(0o600)
    return _record_expiry(_fingerprint(key), datetime.date.today() + datetime.timedelta(days=KEY_LIFE_DAYS))


def has_key():
    return bool(os.environ.get("GARMIN_PERSONAL_API_KEY") or (KEY_FILE.exists() and KEY_FILE.read_text().strip()))


def api_key():
    key = os.environ.get("GARMIN_PERSONAL_API_KEY")
    if not key and KEY_FILE.exists():
        key = KEY_FILE.read_text().strip()
    if not key:
        raise GarminError(f"No Garmin API key. Create one at {KEY_PAGE} and save it to {KEY_FILE}")
    return key


def request(path, auth, method="GET", params=None):
    url = BASE + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, method=method, headers={"Authorization": auth, "Accept": "*/*"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise GarminError(f"Garmin refused your API key (HTTP {e.code}): it has probably expired. "
                              f"Make a new one on Garmin's API key page and paste it in.", expired=True) from e
        raise GarminError(f"Garmin API error {e.code} on {path}: {e.read()[:300]!r}") from e


def token(key):
    """Exchange the API key for a 24-hour access token (there are no refresh tokens)."""
    body = request("/personalapitoken-service/personal-api/personal-api-key/token",
                   "ApiKey " + key, method="POST").decode().strip()
    if body.startswith("{"):  # tolerate a JSON wrapper if Garmin ever adds one
        d = json.loads(body)
        body = d.get("access_token") or d.get("accessToken") or d.get("token") or ""
    if not body:
        raise GarminError("Garmin returned an empty token")
    return body


def list_activities(bearer, start_date):
    """Yield activity summaries on or after start_date (YYYY-MM-DD)."""
    start = 0
    while True:
        raw = request("/activitylist-service/activities/search/activities", "Bearer " + bearer,
                      params={"start": start, "limit": PAGE, "startDate": start_date})
        data = json.loads(raw)
        if isinstance(data, dict):  # unwrap {"activityList": [...]} style responses
            data = next((v for v in data.values() if isinstance(v, list)), [])
        if not data:
            return
        yield from data
        if len(data) < PAGE:
            return
        start += PAGE


def download_fit(bearer, activity_id):
    """Return [(name, bytes)] of the .fit files in the activity's original-file zip."""
    raw = request(f"/download-service/files/activity/{int(activity_id)}", "Bearer " + bearer)
    if raw[:2] != b"PK":  # a bare .fit
        return [(f"{activity_id}.fit", raw)]
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        return [(Path(n).name, z.read(n)) for n in z.namelist() if n.lower().endswith(".fit")]


def sync(dest, since, seen):
    """Download activities since `since` whose Garmin id is not in `seen` into `dest`.
    Returns [(garmin_id, path, title)]."""
    bearer = token(api_key())
    out = []
    for a in list_activities(bearer, since):
        aid = str(a.get("activityId") or a.get("activity_id") or "")
        if not aid or aid in seen:
            continue
        day = str(a.get("startTimeLocal") or a.get("startTimeGMT") or "")[:10] or "unknown"
        for i, (_, data) in enumerate(download_fit(bearer, aid)):
            p = dest / f"{day}_{aid}{'' if i == 0 else f'-{i}'}.fit"
            p.write_bytes(data)
            out.append((aid, p, a.get("activityName")))
            print(f"downloaded {p.name}  {a.get('activityName') or ''}")
    return out
