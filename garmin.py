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
    pass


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
            raise GarminError(f"Garmin refused the key or token (HTTP {e.code}). The key may have "
                              f"expired: make a new one at {KEY_PAGE}") from e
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
