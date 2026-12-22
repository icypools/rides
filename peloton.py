"""Your Peloton classes: totals and second-by-second power, cadence, speed, resistance and heart rate.

Peloton has no public API. This uses the one its own website uses (api.onepeloton.com), the
same way the community Home Assistant integration does (github.com/edwork/homeassistant-peloton-sensor):
sign in once with your Peloton email and password through Peloton's login service, keep the
refresh token it gives back, and use that from then on.

Your login lives in the macOS Keychain, never in a file:
    security add-generic-password -s rides-peloton -a YOUR_EMAIL -w
(it asks for the password). After the first sign-in the script stores a refresh token in the
Keychain too (service rides-peloton-token) and doesn't need the password again.

Each class's raw data is kept in iCloud Drive › Rides › Activities ›
Peloton (one JSON per workout) so the database can be
rebuilt without downloading again.
"""
import datetime as dt
import json
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request

from paths import PELOTON_DIR, write_atomic

API = "https://api.onepeloton.com"
TOKEN_URL = "https://auth.onepeloton.com/oauth/token"
CLIENT_ID = "mgsmWCD0A8Qn6uz6mmqI6qeBNHH9IPwS"   # Peloton's own web app (they offer no other)
LOGIN_SERVICE, TOKEN_SERVICE = "rides-peloton", "rides-peloton-token"
REMOVED = PELOTON_DIR / "removed.json"   # classes to leave out of Rides: [{"id": ..., "title": ...}]


class PelotonError(Exception):
    pass


def _keychain(service, field=None):
    args = ["security", "find-generic-password", "-s", service]
    r = subprocess.run(args + (["-w"] if field is None else []), capture_output=True, text=True)
    if r.returncode != 0:
        return None
    if field is None:
        return r.stdout.strip()
    for line in r.stdout.splitlines():   # attributes, e.g. "acct"<blob>="me@example.com"
        if f'"{field}"' in line and "=" in line:
            v = line.split("=", 1)[1].strip()
            return v.strip('"') if v != "<NULL>" else None
    return None


def _save_token(token):
    subprocess.run(["security", "add-generic-password", "-U", "-s", TOKEN_SERVICE, "-a", "refresh",
                    "-w", token], check=True, capture_output=True)


def _move_old_token():
    """Before it was called Rides, the token was saved as ridelog-peloton-token: move it over once."""
    if _keychain(TOKEN_SERVICE) is None:
        old = _keychain("ridelog-peloton-token")
        if old:
            _save_token(old)
            subprocess.run(["security", "delete-generic-password", "-s", "ridelog-peloton-token"], capture_output=True)


def has_login():
    _move_old_token()
    return bool(_keychain(TOKEN_SERVICE) or _keychain(LOGIN_SERVICE))


def sign_in(email, password):
    """Sign in from the app's Import page. Only the renewable token Peloton gives back is kept
    (in the Keychain); the password is used once and not saved."""
    d = _post(TOKEN_URL, {"grant_type": "password", "client_id": CLIENT_ID,
                          "scope": "openid offline_access", "username": email, "password": password})
    if not d.get("refresh_token"):
        raise PelotonError("Peloton signed you in but gave no token to keep.")
    _save_token(d["refresh_token"])


def sign_out():
    for service in (TOKEN_SERVICE, LOGIN_SERVICE):
        subprocess.run(["security", "delete-generic-password", "-s", service], capture_output=True)


def _post(url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise PelotonError(f"Peloton sign-in failed (HTTP {e.code}): {e.read()[:200]!r}") from e


def access_token():
    """A fresh access token, from the saved refresh token (or a one-time sign-in)."""
    _move_old_token()
    refresh = _keychain(TOKEN_SERVICE)
    if refresh:
        try:
            return _post(TOKEN_URL, {"grant_type": "refresh_token", "client_id": CLIENT_ID,
                                     "refresh_token": refresh})["access_token"]
        except PelotonError:
            pass   # expired or revoked: sign in again below
    email, password = _keychain(LOGIN_SERVICE, "acct"), _keychain(LOGIN_SERVICE)
    if not (email and password):
        raise PelotonError("No Peloton login. Add it to the Keychain with:\n"
                           "  security add-generic-password -s rides-peloton -a YOUR_EMAIL -w")
    d = _post(TOKEN_URL, {"grant_type": "password", "client_id": CLIENT_ID,
                          "scope": "openid offline_access", "username": email, "password": password})
    if d.get("refresh_token"):
        _save_token(d["refresh_token"])
    return d["access_token"]


class Client:
    def __init__(self):
        self.token = access_token()
        self.user_id = self.get("/api/me")["id"]

    def get(self, path, **params):
        url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
        for attempt in range(5):
            req = urllib.request.Request(url, headers={"Authorization": "Bearer " + self.token,
                                                       "Accept": "application/json",
                                                       "Peloton-Platform": "web"})
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    return json.loads(r.read())
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    time.sleep(int(e.headers.get("Retry-After") or 30))
                    continue
                if e.code == 401 and attempt == 0:
                    self.token = access_token()
                    continue
                raise PelotonError(f"Peloton API error {e.code} on {path}") from e
        raise PelotonError("Peloton kept rate-limiting; try again later")

    def cycling_workouts(self):
        page = 0
        while True:
            d = self.get(f"/api/user/{self.user_id}/workouts", sort_by="-created", page=page,
                         limit=100, joins="ride,ride.instructor")
            for w in d.get("data", []):
                if w.get("fitness_discipline") == "cycling":
                    yield w
            if page + 1 >= d.get("page_count", 0):
                return
            page += 1

    def graph(self, workout_id):
        return self.get(f"/api/workout/{workout_id}/performance_graph", every_n=1)



def class_files():
    return sorted(p for p in PELOTON_DIR.glob("*.json") if p != REMOVED)


def removed():
    """Ids of the classes you don't want in Rides."""
    return {c["id"] for c in json.loads(REMOVED.read_text())} if REMOVED.exists() else set()


def download(progress=print):
    """Save every cycling class's workout + second-by-second graph to PELOTON_DIR (skips ones
    already saved). Returns the paths of all saved classes."""
    PELOTON_DIR.mkdir(parents=True, exist_ok=True)
    c = Client()
    skip = removed()
    out = []
    for w in c.cycling_workouts():
        if w.get("status") != "COMPLETE" or w["id"] in skip:
            continue
        p = PELOTON_DIR / f"{w['id']}.json"
        if not p.exists():
            w["performance_graph"] = c.graph(w["id"])
            write_atomic(p, json.dumps(w, separators=(",", ":")))
            progress(f"peloton: saved {dt.datetime.fromtimestamp(w['start_time']):%Y-%m-%d} "
                     f"{(w.get('ride') or {}).get('title', '')}")
            time.sleep(0.3)
        out.append(p)
    return out


def streams(w):
    """(seconds, {slug: values}, {slug: unit}) at 1 s from a saved workout."""
    g = w["performance_graph"]
    every = g.get("every_n") or 1
    secs = g.get("seconds_since_pedaling_start") or []
    m = {x["slug"]: x.get("values") or [] for x in g.get("metrics", [])}
    for x in g.get("metrics", []):           # bike speed can sit under alternatives
        for alt in x.get("alternatives") or []:
            m.setdefault(alt["slug"], alt.get("values") or [])
    n = max([len(v) for v in m.values()] + [len(secs)] + [0])
    if not secs:
        secs = [i * every for i in range(n)]
    units = {x["slug"]: x.get("display_unit") for x in g.get("metrics", [])}
    return secs, m, units
