/* Rides web app: reads rides.sqlite in the browser with sql.js. */
"use strict";

let db;
const app = document.getElementById("app");
const charts = [];
let map;

// ------------------------------------------------------------ units & formatting
let imperial = localStorage.getItem("units") !== "metric";
const profileUnits = () => ({ dk: imperial ? 1 / 1609.344 : 1 / 1000, ak: imperial ? 3.28084 : 1 });   // metres → mi/km, ft/m
const unitsBtn = document.getElementById("units");
function setUnitsLabel() { unitsBtn.textContent = imperial ? "mi / ft" : "km / m"; }
unitsBtn.onclick = () => { imperial = !imperial; localStorage.setItem("units", imperial ? "imperial" : "metric"); setUnitsLabel(); route(); };
setUnitsLabel();
const setHeaderHeight = () => document.documentElement.style.setProperty("--hdr", document.querySelector("header").offsetHeight + "px");
setHeaderHeight();
window.addEventListener("resize", setHeaderHeight);

const fmt = {
  dist: m => m == null ? "–" : (imperial ? m / 1609.344 : m / 1000).toLocaleString(undefined, { minimumFractionDigits: 1, maximumFractionDigits: 1 }),
  distU: () => imperial ? "mi" : "km",
  elev: m => m == null ? "–" : Math.round(imperial ? m * 3.28084 : m).toLocaleString(),
  elevU: () => imperial ? "ft" : "m",
  speed: ms => ms == null ? "–" : (imperial ? ms * 2.236936 : ms * 3.6).toFixed(1),
  speedU: () => imperial ? "mph" : "km/h",
  temp: c => c == null ? "–" : imperial ? Math.round(c * 9 / 5 + 32) + "°F" : Math.round(c) + "°C",
  dur(s) {
    if (s == null) return "–";
    s = Math.round(s);
    const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), sec = s % 60;
    return h ? `${h}:${String(m).padStart(2, "0")}:${String(sec).padStart(2, "0")}` : `${m}:${String(sec).padStart(2, "0")}`;
  },
  int: v => v == null ? "–" : Math.round(v).toLocaleString(),
  date: ts => new Date(ts * 1000).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" }),
  dateTime: ts => new Date(ts * 1000).toLocaleString(undefined, { weekday: "short", year: "numeric", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }),
  durLabel: d => d < 60 ? d + "s" : d < 3600 ? d / 60 + "m" : d / 3600 + "h",
};
// Ride kinds come from the data (activities.category); the label is the category name itself.
const catLabel = c => String(c || "other").replace(/[-_]/g, " ").replace(/^./, ch => ch.toUpperCase());
const kindBadge = cat => `<span class="badge ${esc(cat)}">${esc(catLabel(cat))}</span>`;
// Which kinds of ride to hide everywhere in the app (header checkboxes), saved between visits.
// Any kind not unticked is shown, so a new kind of ride shows up without changing the code.
let hidden = new Set(JSON.parse(localStorage.getItem("hiddenCats") || "[]"));
const catSql = (alias = "") => hidden.size
  ? `coalesce(${alias}category, '') NOT IN (${[...hidden].map(c => `'${c.replace(/'/g, "")}'`).join(",")})` : "1";
function catBoxes() {
  const present = q("SELECT category c, count(*) n FROM activities GROUP BY 1 ORDER BY n DESC");
  const el = document.getElementById("cats");
  el.innerHTML = present.map(r => `<label><input type="checkbox" value="${esc(r.c)}" ${hidden.has(r.c) ? "" : "checked"}> ${esc(catLabel(r.c))}</label>`).join("");
  el.onchange = () => {
    hidden = new Set([...el.querySelectorAll("input:not(:checked)")].map(i => i.value));
    localStorage.setItem("hiddenCats", JSON.stringify([...hidden]));
    route();
  };
}
// The "where" menu on Rides and Segments: one choice shared by both pages, offering only places
// with rides of the kinds ticked at the top (untick Zwift and the Zwift worlds leave the menu).
const placeLabel = w => w === "portal" ? "Zwift · Climb Portal" : w === "zwift" ? "Zwift · Other"
  : ["outdoor", "peloton"].includes(w) ? catLabel(w) : "Zwift · " + w.replace(/-/g, " ").replace(/\b\w/g, c => c.toUpperCase());
function placeMenu(id, places) {
  const cur = localStorage.getItem("place") || "";
  return `<select id="${id}" onchange="localStorage.setItem('place', this.value)" title="Where: follows the kinds of ride ticked at the top right"><option value="">Everywhere</option>${places.map(w =>
    `<option value="${esc(w)}" ${w === cur ? "selected" : ""}>${esc(placeLabel(w))}</option>`).join("")}</select>`;
}
const placePicked = id => document.getElementById(id).value;
// Menus: the app's drop-downs open as a list below the control. (A native menu on the Mac opens
// over the control with the current choice under the mouse, and gets cut off at the window's top.)
// Each <select> stays in the page, hidden, and keeps its value and events, so code uses it as before.
function menuFor(sel) {
  if (sel.dataset.menu) return;
  sel.dataset.menu = "1";
  const wrap = document.createElement("span"), btn = document.createElement("button");
  wrap.className = "menu-wrap"; btn.type = "button"; btn.className = "menu-btn";
  if (sel.title) btn.title = sel.title;
  sel.replaceWith(wrap); wrap.append(btn, sel);
  const sync = () => { btn.textContent = sel.selectedOptions[0]?.textContent ?? ""; btn.disabled = sel.disabled; };
  let list = null;
  const close = () => { list?.remove(); list = null; document.removeEventListener("mousedown", outside, true); };
  const outside = e => { if (!wrap.contains(e.target)) close(); };
  btn.onclick = () => {
    if (list) return close();
    list = document.createElement("div");
    list.className = "dropdown menu-list";
    list.innerHTML = [...sel.options].map((o, i) => `<div class="opt${o.selected ? " on" : ""}" data-i="${i}">${esc(o.textContent)}</div>`).join("");
    list.onclick = e => {
      const o = e.target.closest(".opt");
      if (!o) return;
      sel.selectedIndex = +o.dataset.i;
      close(); sync();
      sel.dispatchEvent(new Event("input", { bubbles: true }));
      sel.dispatchEvent(new Event("change", { bubbles: true }));
    };
    wrap.append(list);
    list.style.maxHeight = Math.max(160, innerHeight - btn.getBoundingClientRect().bottom - 16) + "px";   // down to the window's bottom
    list.querySelector(".on")?.scrollIntoView({ block: "nearest" });
    document.addEventListener("mousedown", outside, true);
  };
  btn.onkeydown = e => { if (e.key === "Escape") close(); };
  sel.addEventListener("input", sync);
  new MutationObserver(sync).observe(sel, { attributes: true, childList: true, subtree: true });
  // A value set from code (a saved filter) doesn't fire an event: catch it when it's set.
  const desc = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value");
  Object.defineProperty(sel, "value", { get() { return desc.get.call(this); }, set(v) { desc.set.call(this, v); sync(); } });
  sync();
}
new MutationObserver(() => document.querySelectorAll("#app select:not([data-menu]), header select:not([data-menu])").forEach(menuFor))
  .observe(document.body, { childList: true, subtree: true });
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const css = name => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

function q(sql, params = []) {
  const st = db.prepare(sql);
  st.bind(params);
  const out = [];
  while (st.step()) out.push(st.getAsObject());
  st.free();
  return out;
}
const q1 = (sql, p) => q(sql, p)[0];
// The second-by-second records aren't in the copy of the database the page loads (they are most
// of its size): queries on them go to the app's server, which answers in a few milliseconds, so
// a plain synchronous request keeps the pages' code simple.
function qRecords(sql, params = []) {
  const x = new XMLHttpRequest();
  x.open("POST", "api/q", false);
  x.setRequestHeader("Content-Type", "application/json");
  x.send(JSON.stringify({ sql, params }));
  const r = JSON.parse(x.responseText);
  if (r.error) throw new Error(r.error);
  return r.rows.map(row => Object.fromEntries(r.cols.map((c, i) => [c, row[i]])));
}

// ------------------------------------------------------------ loading
let SQL;
async function fetchDb(label) {
  const res = await fetch("rides.sqlite", { cache: "no-cache" });
  if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error || `Could not load rides.sqlite (HTTP ${res.status})`);
  const total = +res.headers.get("content-length") || 0;
  const reader = res.body.getReader();
  const parts = []; let got = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    parts.push(value); got += value.length;
    if (label) label.textContent = `Loading rides… ${(got / 1e6).toFixed(0)}${total ? " / " + (total / 1e6).toFixed(0) : ""} MB`;
  }
  const buf = new Uint8Array(got); let o = 0;
  for (const p of parts) { buf.set(p, o); o += p.length; }
  return new SQL.Database(buf);
}

const banner = document.getElementById("banner");
function say(text, kind = "") { banner.textContent = text; banner.className = kind; banner.hidden = !text; }

// When opened through the Rides app, check Garmin for new rides and keep the app alive.
async function syncWithGarmin() {
  try { if (!(await fetch("api/ping")).ok) return; } catch { return; }  // plain static hosting: nothing to do
  setInterval(() => fetch("api/ping").catch(() => {}), 20000);
  window.addEventListener("pagehide", () => navigator.sendBeacon("api/bye"));
  checkGarmin();
}

// Cmd-R in the Rides app calls this: fetch new rides from Garmin and redraw the page you're on,
// keeping your place.
let checking = false;
async function checkGarmin() {
  if (checking) return;
  checking = true;
  say("Checking Garmin for new rides…");
  try {
    const r = await (await fetch("api/sync", { method: "POST" })).json();
    keyNotice(r);
    if (r.error) return say(r.error, "error");
    // Rides can also arrive without this window asking (another window's sync, a command-line
    // import), so reload whenever the server has rides this window doesn't.
    const mine = q1("SELECT count(*) n, max(start_ts) newest FROM activities");
    const stale = r.rides != null && (r.rides !== mine.n || r.newest !== mine.newest);
    if (!r.added && !stale) { say("Up to date with Garmin."); return setTimeout(() => say(""), 4000); }
    const y = window.scrollY;
    db = await fetchDb();
    route();
    requestAnimationFrame(() => window.scrollTo(0, y));
    say(r.added ? `Added ${r.added} new ride${r.added > 1 ? "s" : ""} from Garmin.` : "Loaded your latest rides.", "ok");
    setTimeout(() => say(""), 8000);
  } catch (e) {
    say("Could not reach the Rides app to sync: " + e.message, "error");
  } finally {
    checking = false;
  }
}

// Garmin API key: a notice from 3 weeks before it expires (or once Garmin refuses it), with a
// link to Garmin's key page and a box to paste the new key into.
function keyNotice(r) {
  const el = document.getElementById("key-notice");
  if (r.no_key) {
    el.innerHTML = `<b>No Garmin API key yet, so rides from Garmin and Zwift can't come in.</b>
      <a href="#/import">Add one on the Import page.</a>`;
    el.dataset.noKey = "1";   // shown on every page but Import (see route)
    el.hidden = location.hash.startsWith("#/import");
    return;
  }
  delete el.dataset.noKey;
  const days = r.key_days_left;
  if (!r.key_expired && !(days <= 21)) { el.hidden = true; return; }
  const when = r.key_expires ? new Date(r.key_expires + "T12:00").toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" }) : "";
  el.innerHTML = `<b>${r.key_expired ? "Your Garmin API key has expired, so new rides can't sync."
      : days <= 0 ? "Your Garmin API key expires today." : `Your Garmin API key expires in ${days} day${days === 1 ? "" : "s"} (${when}).`}</b>
    Make a new one on <a href="${r.key_page}" target="_blank">Garmin's API key page</a>, then paste it here:
    <input id="key-new" type="password" placeholder="New API key" size="28"> <button id="key-save">Save key</button>
    <span id="key-msg" class="muted"></span>`;
  el.hidden = false;
  document.getElementById("key-save").onclick = async () => {
    const key = document.getElementById("key-new").value.trim(), msg = document.getElementById("key-msg");
    if (!key) return;
    msg.textContent = "Checking with Garmin…";
    const res = await (await fetch("api/key", { method: "POST", body: JSON.stringify({ key }) })).json();
    if (!res.ok) { msg.textContent = res.error; return; }
    el.hidden = true;
    say("New Garmin key saved. It's good until " + new Date(res.key_expires + "T12:00").toLocaleDateString() + ".", "ok");
    setTimeout(() => say(""), 8000);
    checkGarmin();
  };
}

// Back navigation: the pages you came through (to enable the Back button) and where you had scrolled.
const navStack = [location.hash || "#/"], scrollAt = {};
const backBtn = () => { document.getElementById("back").disabled = navStack.length < 2; };

async function load() {
  SQL = await initSqlJs({ locateFile: f => `https://cdnjs.cloudflare.com/ajax/libs/sql.js/1.10.3/${f}` });
  try {   // the app's first start on a Mac: the database is being made from iCloud Drive › Rides
    if ((await (await fetch("api/ping")).json()).rebuilding)
      document.getElementById("loading").textContent = "Setting up your rides from iCloud Drive. The first time can take 10 minutes or more…";
  } catch {}
  db = await fetchDb(document.getElementById("loading"));
  window.addEventListener("hashchange", e => {
    // Remember where you were on the page you left; going back puts you there again.
    const from = new URL(e.oldURL).hash || "#/";
    scrollAt[from] = window.scrollY;
    const here = location.hash || "#/";
    const back = navStack.length > 1 && navStack[navStack.length - 2] === here;
    if (back) navStack.pop(); else navStack.push(here);
    route();
    if (back && scrollAt[here]) requestAnimationFrame(() => window.scrollTo(0, scrollAt[here]));
    backBtn();
  });
  document.getElementById("back").onclick = () => history.back();
  catBoxes();
  route();
  backBtn();
  syncWithGarmin();
}

function clear() {
  while (charts.length) charts.pop().destroy();
  if (map) { map.remove(); map = null; }
  window.scrollTo(0, 0);
}

function route() {
  if (!db) return;
  clear();
  const h = location.hash.replace(/^#\/?/, "").split("/");
  document.querySelectorAll("nav a").forEach(a => a.classList.toggle("on",
    a.dataset.nav === (h[0] === "ride" || h[0] === "" || h[0] === "rides" ? "rides" : h[0] === "segment" ? "segments" : h[0])));
  const kn = document.getElementById("key-notice");
  if (kn.dataset.noKey) kn.hidden = h[0] === "import";
  if (h[0] === "ride") return ridePage(+h[1]);
  if (h[0] === "trends") return trendsPage();
  if (h[0] === "segments") return segmentsPage();
  if (h[0] === "segment") return segmentPage(+h[1]);
  if (h[0] === "plan") return planPage();
  if (h[0] === "import") return importPage();
  if (h[0] === "rides" && h[1] && h[2]) return ridesPage(+h[1], +h[2]);
  ridesPage();
}

// ------------------------------------------------------------ charts
function lineChart(el, datasets, opts = {}) {
  Chart.defaults.color = css("--muted");
  Chart.defaults.borderColor = css("--line");
  const c = new Chart(el, {
    type: opts.type || "line",
    data: { labels: opts.labels, datasets },
    options: {
      animation: false, responsive: true, maintainAspectRatio: false, parsing: opts.parsing ?? true,
      interaction: { mode: "index", intersect: false }, onHover: opts.onHover, onClick: opts.onClick,
      plugins: { legend: { display: datasets.length > 1, labels: { boxWidth: 12 } }, tooltip: opts.tooltip || {},
                 decimation: { enabled: !!opts.decimate, algorithm: "lttb", samples: 800 } },
      elements: { point: { radius: opts.points ? 3 : 0 }, line: { borderWidth: 1.5 } },
      scales: Object.assign({
        x: opts.x || {},
        y: Object.assign({ beginAtZero: opts.zero ?? false, title: { display: !!opts.yTitle, text: opts.yTitle } }, opts.y || {}),
      }, opts.scales || {}),
    },
  });
  charts.push(c);
  return c;
}

// ------------------------------------------------------------ rides list
// "Week of Mar 3, 2025" or "March 2025" for a period from Trends (seconds; months start on the 1st).
function periodLabel(from, to) {
  const a = new Date(from * 1000);
  return to - from > 8 * 86400 ? a.toLocaleDateString(undefined, { month: "long", year: "numeric" })
    : "Week of " + a.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
}
// Outdoor rides passing within rKm of a place: {activity id: km from the place}. Uses the ~500 m
// grid squares each ride goes through (route_cells), so it's quick.
const CELL = 0.005;
function ridesNear(p, rKm) {
  if (p.kind === "road") return ridesOnRoad(p);
  const dLa = rKm / 111 + CELL, dLo = rKm / (111 * Math.cos(p.lat * Math.PI / 180)) + CELL;
  const out = {};
  for (const c of q(`SELECT activity_id id, la, lo FROM route_cells WHERE la BETWEEN ? AND ? AND lo BETWEEN ? AND ?`,
      [Math.floor((p.lat - dLa) / CELL), Math.ceil((p.lat + dLa) / CELL), Math.floor((p.lon - dLo) / CELL), Math.ceil((p.lon + dLo) / CELL)])) {
    const d = Math.max(0, km(p.lat, p.lon, c.la * CELL, c.lo * CELL) - 0.3);   // 0.3: the square's half-width
    if (d <= rKm && !(out[c.id] <= d)) out[c.id] = d;
  }
  return out;
}

// Rides that travel along a road (not just cross it): they pass through several of the ~500 m
// squares the road goes through. {activity id: 0}.
function ridesOnRoad(p) {
  const cells = new Set(p.points.map(([la, lo]) => Math.round(la / CELL) + "," + Math.round(lo / CELL)));
  const las = p.points.map(x => x[0]), los = p.points.map(x => x[1]);
  const need = Math.min(4, Math.max(1, Math.ceil(cells.size / 2)));
  const n = {};
  for (const c of q(`SELECT activity_id id, la, lo FROM route_cells WHERE la BETWEEN ? AND ? AND lo BETWEEN ? AND ?`,
      [Math.round(Math.min(...las) / CELL), Math.round(Math.max(...las) / CELL), Math.round(Math.min(...los) / CELL), Math.round(Math.max(...los) / CELL)]))
    if (cells.has(c.la + "," + c.lo)) n[c.id] = (n[c.id] || 0) + 1;
  return Object.fromEntries(Object.entries(n).filter(([, k]) => k >= need).map(([id]) => [id, 0]));
}

function ridesPage(from, to) {
  const period = from && to ? [from, to] : null;   // a week or month picked on Trends
  const hasCells = !!q1("SELECT 1 x FROM sqlite_master WHERE name = 'route_cells'");
  const years = q("SELECT DISTINCT strftime('%Y', start_ts, 'unixepoch', 'localtime') y FROM activities ORDER BY y DESC").map(r => r.y);
  const places = q(`SELECT world w FROM activities WHERE ${catSql()} AND world IS NOT NULL GROUP BY world
      ORDER BY world = 'outdoor' DESC, world = 'peloton' DESC, world = 'zwift', world`).map(r => r.w);
  if (q1(`SELECT 1 x FROM activities WHERE ${catSql()} AND title LIKE 'Climb Portal:%' LIMIT 1`)) places.push("portal");
  app.innerHTML = `
    <div class="toolbar">
      ${placeMenu("f-place", places)}
      <select id="f-year"><option value="">All years</option>${years.map(y => `<option>${y}</option>`).join("")}</select>
      <input id="f-text" placeholder="Search titles" size="22">
      ${hasCells ? placeBoxHtml("r") : ""}
      ${period ? `<span class="chip">${esc(periodLabel(...period))} <a href="#/rides" title="Show all rides">×</a></span>` : ""}
      <span class="count" id="count"></span>
    </div>
    <div id="r-near-at" class="near-chips"></div>
    <div class="scroll"><table><thead><tr>
      <th>Date</th><th>Title</th><th></th><th class="num">Distance</th><th class="num">Time</th>
      <th class="num">Elev</th><th class="num">Speed</th><th class="num">Avg W</th><th class="num" title="Normalized power: your average power weighted for surges, a better measure of effort than plain average">NP</th><th class="num">HR</th>
    </tr></thead><tbody id="rows"></tbody></table></div>`;
  const f = JSON.parse(sessionStorage.getItem("rideFilter") || "{}");
  ["year", "text"].forEach(k => { if (f[k]) document.getElementById("f-" + k).value = f[k]; });
  if (period) document.getElementById("f-year").hidden = true;
  const home = homeArea();
  const picker = hasCells ? placePicker("r", { saved: f.near, radius: f.radius || 5, noun: "ride", onChange: () => render(),
    home, count: (p, r) => Object.keys(ridesNear(p, r)).length }) : { places: [] };
  const render = () => {
    const year = document.getElementById("f-year").value,
      text = document.getElementById("f-text").value.trim(), place = placePicked("f-place");
    const near = picker.places;
    if (!period) sessionStorage.setItem("rideFilter", JSON.stringify({ year, text, near, radius: picker.radius?.() }));
    let away = null;
    if (near.length) {   // rides that pass near any ticked place
      away = {};
      for (const p of near) for (const [id, d] of Object.entries(ridesNear(p, picker.radiusKm()))) if (!(away[id] <= d)) away[id] = d;
    }
    const where = [], p = [];
    where.push(catSql());
    if (period) { where.push("start_ts >= ? AND start_ts < ?"); p.push(...period); }
    else if (year) { where.push("strftime('%Y', start_ts, 'unixepoch', 'localtime') = ?"); p.push(year); }
    if (text) { where.push("title LIKE ?"); p.push(`%${text}%`); }
    if (place === "portal") where.push("title LIKE 'Climb Portal:%'");
    else if (place) { where.push("world = ?"); p.push(place); }
    if (away) where.push(`id IN (${Object.keys(away).join(",") || "NULL"})`);
    const rows = q(`SELECT id, start_ts, title, category, distance_m, moving_s, ascent_m, avg_speed, avg_power, np, avg_hr
      FROM activities ${where.length ? "WHERE " + where.join(" AND ") : ""} ORDER BY start_ts DESC`, p);
    const tot = rows.reduce((a, r) => (a.d += r.distance_m || 0, a.t += r.moving_s || 0, a), { d: 0, t: 0 });
    document.getElementById("count").textContent =
      `${rows.length.toLocaleString()} rides · ${fmt.dist(tot.d)} ${fmt.distU()} · ${Math.round(tot.t / 3600).toLocaleString()} h`;
    document.getElementById("rows").innerHTML = rows.map(r => `<tr data-id="${r.id}">
      <td>${fmt.date(r.start_ts)}</td><td class="title">${esc(r.title)}</td>
      <td>${kindBadge(r.category)}</td>
      <td class="num">${fmt.dist(r.distance_m)} ${fmt.distU()}</td><td class="num">${fmt.dur(r.moving_s)}</td>
      <td class="num">${fmt.elev(r.ascent_m)} ${fmt.elevU()}</td><td class="num">${fmt.speed(r.avg_speed)} ${fmt.speedU()}</td>
      <td class="num">${fmt.int(r.avg_power)}</td><td class="num">${fmt.int(r.np)}</td><td class="num">${fmt.int(r.avg_hr)}</td></tr>`).join("");
  };
  ["f-place", "f-year"].forEach(id => document.getElementById(id).oninput = render);
  let typing;   // the search box: redraw once typing pauses, not on every letter
  document.getElementById("f-text").oninput = () => { clearTimeout(typing); typing = setTimeout(render, 150); };
  document.getElementById("rows").onclick = e => { const tr = e.target.closest("tr"); if (tr) location.hash = "#/ride/" + tr.dataset.id; };
  render();
}

// ------------------------------------------------------------ one ride
const roadCache = {};
let zwiftWorlds = {};   // slug -> {name, bounds, image, background}: zwiftmap.com's world maps (web/zwift-worlds.json)
fetch("zwift-worlds.json").then(r => r.json()).then(w => { zwiftWorlds = w; }).catch(() => {});
// Zwift has no public georeferenced map, so draw each world from every ride you have
// done there: the roads you have ridden, in white, under the current route.
function worldRoads(world) {
  if (roadCache[world]) return roadCache[world];
  const rows = qRecords(`SELECT r.activity_id a, r.lat_e6 la, r.lon_e6 lo FROM records r JOIN activities a ON a.id = r.activity_id
                  WHERE a.world = ? AND r.lat_e6 IS NOT NULL AND r.t % 4 = 0 ORDER BY r.activity_id, r.t`, [world]);
  const lines = []; let cur = [], prev;
  for (const r of rows) {
    const p = [r.la / 1e6, r.lo / 1e6];
    // new line on a new ride or a jump of more than ~300 m (teleports between route sections)
    if (prev && (r.a !== prev.a || Math.abs(r.la - prev.la) + Math.abs(r.lo - prev.lo) > 3000)) { if (cur.length > 1) lines.push(cur); cur = []; }
    cur.push(p); prev = r;
  }
  if (cur.length > 1) lines.push(cur);
  return (roadCache[world] = lines);
}

// The dot that follows the mouse: a plain HTML element that the browser just moves, rather than
// a canvas shape that redraws the map's drawing layer on every mouse move.
function hoverDot(ll, color) {
  return L.marker(ll, { pane: "hover", interactive: false, keyboard: false,
    icon: L.divIcon({ className: "hover-dot", html: `<span style="background:${color}"></span>`, iconSize: [16, 16], iconAnchor: [8, 8] }) });
}

// Where you ride lately (the middle of your last 200 outdoor starts), or null.
function homeArea() {
  const h = q1("SELECT avg(start_lat) lat, avg(start_lon) lon FROM (SELECT start_lat, start_lon FROM activities WHERE world = 'outdoor' AND start_lat IS NOT NULL ORDER BY start_ts DESC LIMIT 200)");
  return h?.lat != null ? h : null;
}

// OpenStreetMap in grey: ride.py greys each tile once and keeps it on disk, so the map is plain
// pictures (the grey is in the picture itself, so screenshots keep it too).
function greyTiles() {
  // Not while a zoom is under way (that fetched every in-between level), and keep more around the edges.
  return L.tileLayer("/tiles/{z}/{x}/{y}.png", { maxZoom: 19, updateWhenZooming: false, keepBuffer: 4,
    attribution: "&copy; OpenStreetMap contributors" });
}

const SEG_BLUE = "#1c4fd8";   // a segment or range picked inside a ride; the main line (ride or segment) is orange on every map

function drawMap(el, lines, world) {
  const indoor = world && world !== "outdoor";
  map = L.map(el, { zoomSnap: 0.25, scrollWheelZoom: false, preferCanvas: true });
  const hp = map.createPane("hover");   // the hover dot, above start/finish/arrow markers
  hp.style.zIndex = 650; hp.style.pointerEvents = "none";
  if (indoor && zwiftWorlds[world]) {
    // The world map zwiftmap.com uses, placed by its corner coordinates (zwift-data), served by ride.py.
    const w = zwiftWorlds[world];
    el.style.background = w.background;
    const m = map;
    L.imageOverlay(w.image, w.bounds, { attribution: "Map &copy; Zwift" }).addTo(m)
      .on("error", () => { el.style.background = "#cfd8c9";   // no image: draw the roads from your own rides instead
        L.polyline(worldRoads(world), { color: "#fff", weight: 5, opacity: 1, interactive: false }).addTo(m).bringToBack(); });
  } else if (indoor) {
    el.style.background = "#cfd8c9";
    L.polyline(worldRoads(world), { color: "#fff", weight: 5, opacity: 1, interactive: false }).addTo(map);
  } else {
    greyTiles().addTo(map);   // grey, like the Trends map
  }
  let bounds;
  for (const { pts, color, weight, arrows } of lines) {
    if (pts.length < 2) continue;
    if (indoor) L.polyline(pts, { color: "#fff", weight: (weight || 3) + 4, interactive: false }).addTo(map);   // stands out on Zwift's colourful maps
    const pl = L.polyline(pts, { color, weight: weight || 3 }).addTo(map);
    bounds = bounds ? bounds.extend(pl.getBounds()) : pl.getBounds();
    if (arrows) directionMarks(map, pts, color);
  }
  if (bounds) map.fitBounds(bounds, { padding: [20, 20] });
  else map.setView([0, 0], 2);
  return map;
}

// Which way a segment goes: chevrons along the line (spaced on screen, so redrawn on zoom), and a
// start dot and a chequered finish.
function directionMarks(map, pts, color) {
  const group = L.layerGroup().addTo(map);
  const icon = (html, size) => L.divIcon({ className: "dir-mark", html, iconSize: [size, size], iconAnchor: [size / 2, size / 2] });
  const draw = () => {
    group.clearLayers();
    const xy = pts.map(p => map.latLngToLayerPoint(p));
    const gap = 90;
    let next = gap / 2;
    for (let i = 1, run = 0; i < xy.length; i++) {
      const a = xy[i - 1], b = xy[i], len = a.distanceTo(b);
      while (len && run + len >= next) {
        const f = (next - run) / len, p = L.point(a.x + (b.x - a.x) * f, a.y + (b.y - a.y) * f);
        const deg = Math.atan2(b.y - a.y, b.x - a.x) * 180 / Math.PI;
        L.marker(map.layerPointToLatLng(p), { interactive: false, keyboard: false,
          icon: icon(`<svg width="20" height="20" viewBox="-10 -10 20 20" style="transform:rotate(${deg}deg)"><circle r="9" fill="${color}" stroke="#fff" stroke-width="1.5"/><path d="M-2.5,-4.5 L3,0 L-2.5,4.5" fill="none" stroke="#fff" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/></svg>`, 20) }).addTo(group);
        next += gap;
      }
      run += len;
    }
    L.marker(pts[0], { interactive: false, title: "Start",
      icon: icon(`<span class="dir-start" style="border-color:${color}"></span>`, 14) }).addTo(group);
    L.marker(pts[pts.length - 1], { interactive: false, title: "Finish",
      icon: icon(`<span class="dir-finish"></span>`, 16) }).addTo(group);
  };
  map.on("zoomend viewreset", draw);
  map.whenReady(draw);
}

function ridePage(id) {
  const a = q1("SELECT * FROM activities WHERE id = ?", [id]);
  if (!a) { app.innerHTML = "<p>Ride not found.</p>"; return; }
  const recs = qRecords(`SELECT t, lat_e6, lon_e6, alt_dm, dist_m, speed_cms, power, cadence, hr, temp,
    json_extract(extra, '$.resistance') resistance FROM records WHERE activity_id = ? ORDER BY t`, [id]);
  const laps = q("SELECT * FROM laps WHERE activity_id = ? ORDER BY idx", [id]);
  const bests = q("SELECT duration_s, watts FROM power_bests WHERE activity_id = ? ORDER BY duration_s", [id]);
  const efforts = q(`SELECT e.*, s.name, s.kind, s.id sid, s.effort_count, s.distance_m, s.avg_grade FROM segment_efforts e JOIN segments s ON s.id = e.segment_id
                     WHERE e.activity_id = ? ORDER BY e.start_t, e.end_t DESC`, [id]);
  const effW = efforts.some(e => e.avg_power), effHr = efforts.some(e => e.avg_hr);   // columns only when there's data
  // A segment ridden inside a longer one of the same kind (a short climb within a long climb) is its sub-segment.
  for (const e of efforts) e.nested = efforts.some(p => p !== e && p.kind === e.kind && p.start_t <= e.start_t && p.end_t >= e.end_t
                                                     && (p.end_t - p.start_t) > (e.end_t - e.start_t));
  const stat = (v, l) => `<div class="stat"><b>${v}</b><span>${l}</span></div>`;
  const hasGps = a.has_gps;
  app.innerHTML = `
    <h1>${esc(a.title)}</h1>
    <div class="sub">${fmt.dateTime(a.start_ts)} · ${kindBadge(a.category)}
      ${a.category === "zwift" ? esc(a.world.replace(/-/g, " ")) : ""} · ${esc(a.device_product || "")}</div>
    <div class="stats">
      ${stat(fmt.dist(a.distance_m) + " " + fmt.distU(), "Distance")}
      ${stat(fmt.dur(a.moving_s), "Moving time")}
      ${stat(fmt.elev(a.ascent_m) + " " + fmt.elevU(), "Elevation gain")}
      ${stat(fmt.speed(a.avg_speed) + " " + fmt.speedU(), "Avg speed")}
      ${a.has_power ? stat(fmt.int(a.avg_power) + " W", "Avg power") + stat(fmt.int(a.np) + " W", "Normalized power") + stat(fmt.int(a.work_kj) + " kJ", "Work") : ""}
      ${a.avg_hr ? stat(fmt.int(a.avg_hr) + " bpm", "Avg heart rate") : ""}
      ${a.avg_cadence ? stat(fmt.int(a.avg_cadence) + " rpm", "Avg cadence") : ""}
      ${a.avg_temp != null ? stat(fmt.temp(a.avg_temp), "Avg temp") : ""}
      ${a.calories ? stat(fmt.int(a.calories), "Calories") : ""}
    </div>
    <div class="ride-view${hasGps ? "" : " nomap"}">
      ${hasGps ? `<div class="ride-map"><div id="map" class="map"></div></div>` : ""}
      <div class="ride-side">
      <div class="panel" id="ride-charts"><div class="readout" id="readout">Hover a chart to see that moment on every chart and on the map.</div></div>
    ${efforts.length ? `<h2>Segments</h2><div class="scroll seg-box" id="seg-box"><table><thead><tr><th>Segment</th><th></th><th class="num">Length</th><th class="num">Grade</th><th class="num">Time</th>
      <th class="num">Speed</th>${effW ? '<th class="num">Avg W</th>' : ""}${effHr ? '<th class="num">HR</th>' : ""}<th class="num">Rank</th></tr></thead><tbody id="efforts">
      ${efforts.map(e => `<tr data-sid="${e.sid}" data-t0="${e.start_t}" data-t1="${e.end_t}"><td class="title${e.nested ? " nested" : ""}">${esc(e.name)}</td><td><span class="badge ${e.kind}">${e.kind}</span></td>
        <td class="num">${fmt.dist(e.distance_m)} ${fmt.distU()}</td>
        <td class="num">${e.kind === "sprint" || e.avg_grade == null ? "–" : e.avg_grade.toFixed(1) + "%"}</td>
        <td class="num">${fmt.dur(e.elapsed_s)}</td><td class="num">${fmt.speed(e.avg_speed)} ${fmt.speedU()}</td>
        ${effW ? `<td class="num">${fmt.int(e.avg_power)}</td>` : ""}${effHr ? `<td class="num">${fmt.int(e.avg_hr)}</td>` : ""}
        <td class="num">${e.rank === 1 ? '<span class="badge pr">PR</span> ' : ""}${e.rank} / ${e.effort_count}</td></tr>`).join("")}
      </tbody></table></div>` : ""}
    ${bests.length ? `<h2>Best power</h2><div class="panel"><div class="chart"><canvas id="c-bests"></canvas></div></div>` : ""}
    ${laps.length > 1 ? `<h2>Laps</h2><div class="scroll"><table><thead><tr><th>#</th><th class="num">Time</th><th class="num">Distance</th>
      <th class="num">Speed</th><th class="num">Avg W</th><th class="num">Max W</th><th class="num">HR</th><th class="num">Cadence</th></tr></thead><tbody>
      ${laps.map(l => `<tr><td>${l.idx + 1}</td><td class="num">${fmt.dur(l.timer_s)}</td><td class="num">${fmt.dist(l.distance_m)} ${fmt.distU()}</td>
        <td class="num">${fmt.speed(l.avg_speed)} ${fmt.speedU()}</td><td class="num">${fmt.int(l.avg_power)}</td><td class="num">${fmt.int(l.max_power)}</td>
        <td class="num">${fmt.int(l.avg_hr)}</td><td class="num">${fmt.int(l.avg_cadence)}</td></tr>`).join("")}</tbody></table></div>` : ""}
      </div>
    </div>`;

  if (hasGps) {
    const pts = recs.filter(r => r.lat_e6 != null).map(r => [r.lat_e6 / 1e6, r.lon_e6 / 1e6]);
    drawMap(document.getElementById("map"), [{ pts, color: css("--accent") }], a.indoor ? a.world : "outdoor");
  }
  // Hovering the chart puts a dot on the map at the same moment of the ride.
  const gpsRecs = recs.filter(r => r.lat_e6 != null);
  let dot;
  const showAt = t => {
    if (!map || !gpsRecs.length) return;
    let lo = 0, hi = gpsRecs.length - 1;
    while (lo < hi) { const mid = (lo + hi) >> 1; if (gpsRecs[mid].t < t) lo = mid + 1; else hi = mid; }
    if (lo > 0 && t - gpsRecs[lo - 1].t < gpsRecs[lo].t - t) lo--;
    const ll = [gpsRecs[lo].lat_e6 / 1e6, gpsRecs[lo].lon_e6 / 1e6];
    if (!dot) dot = hoverDot(ll, css("--text")).addTo(map);
    else dot.setLatLng(ll);
  };
  const hideDot = () => { if (dot) { dot.remove(); dot = null; } };
  let bandLine;
  const bandOnMap = (t0, t1) => {
    if (bandLine) { bandLine.remove(); bandLine = null; }
    if (t0 == null || !map) return;
    const seg = gpsRecs.filter(r => r.t >= t0 && r.t <= t1).map(r => [r.lat_e6 / 1e6, r.lon_e6 / 1e6]);
    if (seg.length > 1) bandLine = L.polyline(seg, { color: SEG_BLUE, weight: 6 }).addTo(map);
  };
  hoverHooks = { show: showAt, hide: hideDot, band: bandOnMap };
  rideCharts(recs, a);
  if (bests.length) {
    const allTime = Object.fromEntries(q("SELECT duration_s, max(watts) w FROM power_bests GROUP BY duration_s").map(r => [r.duration_s, r.w]));
    lineChart(document.getElementById("c-bests"), [
      { label: "This ride", data: bests.map(b => Math.round(b.watts)), borderColor: css("--power"), backgroundColor: css("--power") },
      { label: "All-time best", data: bests.map(b => Math.round(allTime[b.duration_s])), borderColor: css("--muted"), backgroundColor: css("--muted"), borderDash: [4, 4] },
    ], { labels: bests.map(b => fmt.durLabel(b.duration_s)), points: true, yTitle: "W" });
  }
  // The segments list scrolls in its own box sized to the window, so the map and charts stay in
  // view while you go down the list and hover a segment.
  const box = document.getElementById("seg-box");
  if (box) {
    const fit = () => {
      if (!box.isConnected) return removeEventListener("resize", fit);
      // Room below the charts once they are pinned under the header: the whole box fits on screen.
      const ch = document.getElementById("ride-charts").getBoundingClientRect(), top = parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--hdr")) || 52;
      box.style.maxHeight = Math.max(220, innerHeight - (top + 12) - ch.height - (box.getBoundingClientRect().top - ch.bottom) - 40) + "px";   // 40 px of space below
    };
    fit(); addEventListener("resize", fit);
  }
  const et = document.getElementById("efforts");
  if (et) {
    et.addEventListener("mouseover", e => { const tr = e.target.closest("tr"); if (tr) rideHighlight(+tr.dataset.t0, +tr.dataset.t1); });
    et.addEventListener("mouseleave", () => rideHighlight(null));
    et.onclick = e => { const tr = e.target.closest("tr"); if (tr) location.hash = "#/segment/" + tr.dataset.sid; };
  }
}

let hoverHooks = { show() {}, hide() {}, band() {} };

// One short chart per metric, sharing a time axis. Hovering any of them marks the same
// moment on all charts (line and dot), in the readout, and on the map.
function rideCharts(recs, a) {
  const panel = document.getElementById("ride-charts");
  const readout = document.getElementById("readout");
  const step = Math.max(1, Math.ceil(recs.length / 1500));
  const pts = recs.filter((_, i) => i % step === 0);
  const metrics = [
    { key: "power", k: 1, label: "Power", unit: "W", color: css("--power") },
    { key: "hr", k: 1, label: "Heart rate", unit: "bpm", color: css("--hr") },
    { key: "cadence", k: 1, label: "Cadence", unit: "rpm", color: css("--cad") },
    { key: "resistance", k: 1, label: "Resistance", unit: "%", color: css("--res") },
    { key: "speed_cms", k: imperial ? 0.02236936 : 0.036, label: "Speed", unit: fmt.speedU(), color: css("--speed"), dp: 1 },
    { key: "alt_dm", k: imperial ? 0.328084 : 0.1, label: "Elevation", unit: fmt.elevU(), color: css("--alt"), fill: true },
  ].filter(m => recs.some(r => r[m.key] != null && r[m.key] !== 0));
  if (!metrics.length) {
    panel.innerHTML = `<p class="muted">No recorded data.</p>`;
    return;
  }
  let hoverT = null, band = null;
  const nearest = (data, t) => {
    let lo = 0, hi = data.length - 1;
    while (lo < hi) { const mid = (lo + hi) >> 1; if (data[mid].x < t) lo = mid + 1; else hi = mid; }
    if (lo > 0 && t - data[lo - 1].x < data[lo].x - t) lo--;
    return lo;
  };
  const marker = {
    id: "marker",
    beforeDatasetsDraw(chart) {
      if (!band) return;
      const { ctx, chartArea: ar, scales: { x } } = chart;
      ctx.save();
      ctx.fillStyle = SEG_BLUE + "30";
      const x0 = x.getPixelForValue(band[0]), x1 = x.getPixelForValue(band[1]);
      ctx.fillRect(x0, ar.top, Math.max(2, x1 - x0), ar.bottom - ar.top);
      ctx.restore();
    },
  };
  // The hover line and dots go on a see-through canvas over each chart, so moving the mouse only
  // redraws that thin layer and never the charts themselves.
  const overlays = new Map(), muted = css("--muted");
  const drawHover = c => {
    let o = overlays.get(c);
    if (!o) {
      o = document.createElement("canvas");
      o.style.cssText = "position:absolute;left:0;top:0;pointer-events:none";
      c.canvas.parentNode.appendChild(o); overlays.set(c, o);
    }
    const dpr = window.devicePixelRatio || 1, w = c.canvas.clientWidth, h = c.canvas.clientHeight;
    if (o.width !== Math.round(w * dpr) || o.height !== Math.round(h * dpr)) {
      o.width = Math.round(w * dpr); o.height = Math.round(h * dpr); o.style.width = w + "px"; o.style.height = h + "px";
    }
    const ctx = o.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    if (hoverT == null) return;
    const { chartArea: ar, scales: { x, y } } = c, data = c.data.datasets[0].data, i = nearest(data, hoverT);
    const px = x.getPixelForValue(hoverT);
    ctx.strokeStyle = muted; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(px, ar.top); ctx.lineTo(px, ar.bottom); ctx.stroke();
    if (data[i] && data[i].y != null) {
      ctx.fillStyle = c.data.datasets[0].borderColor; ctx.strokeStyle = "#fff"; ctx.lineWidth = 2;
      ctx.beginPath(); ctx.arc(x.getPixelForValue(data[i].x), y.getPixelForValue(data[i].y), 5, 0, 2 * Math.PI);
      ctx.fill(); ctx.stroke();
    }
  };
  const all = [];
  metrics.forEach((m, idx) => {
    const last = idx === metrics.length - 1;
    const box = document.createElement("div");
    box.className = "mini";
    box.innerHTML = `<div class="mini-label" style="color:${m.color}">${m.label} <span class="muted">${m.unit}</span></div>
      <div class="mini-chart${last ? " last" : ""}"><canvas></canvas></div>`;
    panel.appendChild(box);
    m.data = pts.map(r => ({ x: r.t, y: r[m.key] == null ? null : r[m.key] * m.k }));
    const vals = m.data.map(d => d.y).filter(v => v != null).sort((p, q) => p - q);
    const top = vals[Math.floor(vals.length * 0.995)] ?? 1;   // ignore rare spikes when scaling
    const nice = v => { const st = v > 200 ? 100 : v > 50 ? 20 : v > 20 ? 10 : 5; return Math.ceil(v / st) * st; };
    const yMax = m.key === "alt_dm" ? undefined : nice(top * 1.1);
    const c = new Chart(box.querySelector("canvas"), {
      type: "line",
      data: { datasets: [{ data: m.data, borderColor: m.color, backgroundColor: m.fill ? m.color + "33" : m.color,
        fill: !!m.fill, spanGaps: m.fill ? true : Math.max(30, step * 10), borderWidth: 1.2, pointRadius: 0 }] },
      options: {
        animation: false, responsive: true, maintainAspectRatio: false, parsing: false, events: [],
        layout: { padding: { left: 16, right: 28 } },
        plugins: { legend: { display: false }, tooltip: { enabled: false } },
        scales: {
          x: { type: "linear", min: 0, max: recs.at(-1).t, ticks: { display: last, callback: v => fmt.dur(v), maxTicksLimit: 10 } },
          y: { beginAtZero: m.key !== "alt_dm", max: yMax, ticks: { maxTicksLimit: 3, callback: v => Math.round(v).toLocaleString() },
               afterFit: s => { s.width = 48; } },
        },
      },
      plugins: [marker],
    });
    charts.push(c); all.push(c);
  });
  const show = t => {
    hoverT = Math.max(0, Math.min(t, recs.at(-1).t));
    hoverHooks.show(hoverT);   // the map dot first: it is what the eye follows
    all.forEach(drawHover);
    readout.innerHTML = `<b>${fmt.dur(hoverT)}</b>` + metrics.map(m => {
      const v = m.data[nearest(m.data, hoverT)]?.y;
      return ` · <span style="color:${m.color}">${v == null ? "–" : m.dp ? v.toFixed(m.dp) : Math.round(v).toLocaleString()} ${m.unit}</span>`;
    }).join("");
  };
  const hide = () => {
    hoverT = null; all.forEach(drawHover); hoverHooks.hide();
    readout.textContent = "Hover a chart to see that moment on every chart and on the map.";
  };
  all.forEach(c => {
    c.canvas.addEventListener("touchmove", e => {
      const r = c.canvas.getBoundingClientRect();
      show(c.scales.x.getValueForPixel(e.touches[0].clientX - r.left)); e.preventDefault();
    }, { passive: false });
  });
  // Anywhere over the charts panel follows the mouse, gaps and labels between the charts too
  // (all charts share the same x scale, so one chart maps the position to a time).
  panel.addEventListener("mousemove", e => {
    const c = all[0], x = e.clientX - c.canvas.getBoundingClientRect().left, ar = c.chartArea;
    show(c.scales.x.getValueForPixel(Math.max(ar.left, Math.min(ar.right, x))));
  });
  panel.addEventListener("mouseleave", hide);
  // Hovering a segment row shades that stretch on every chart and draws it on the map.
  rideHighlight = (t0, t1) => {
    band = t0 == null ? null : [t0, t1];
    all.forEach(c => c.draw());
    hoverHooks.band(t0, t1);
  };
}
let rideHighlight = () => {};

// ------------------------------------------------------------ trends
function weekStart(ts) {
  const d = new Date(ts * 1000); d.setHours(0, 0, 0, 0);
  d.setDate(d.getDate() - (d.getDay() + 6) % 7);
  return d.getTime();
}
const ymd = ms => new Date(ms).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });

// Every outdoor route in the chosen time frame on one map (route_lines: a point every ~100 m),
// zoomed in on the area you rode most then; zoom out to see everywhere else.
function lifetimeMap() {
  const el = document.getElementById("life-map"), panel = el.closest(".panel");
  if (!q1("SELECT 1 x FROM sqlite_master WHERE name = 'route_lines'")) { panel.hidden = panel.previousElementSibling.hidden = true; return () => {}; }
  const m = L.map(el, { zoomSnap: 0.25, scrollWheelZoom: false, preferCanvas: true });
  charts.push({ destroy: () => m.remove(), canvas: {} });
  greyTiles().addTo(m);
  m.on("click", () => m.scrollWheelZoom.enable());
  m.on("mouseout", () => m.scrollWheelZoom.disable());
  const group = L.layerGroup().addTo(m), color = css("--accent");   // the same orange as every ride line
  return since => {
    group.clearLayers();
    const where = `a.start_ts >= ${Math.floor(since)} AND ${catSql("a.")}`;
    const lines = q(`SELECT l.line FROM route_lines l JOIN activities a ON a.id = l.activity_id WHERE ${where}`).map(r => JSON.parse(r.line));
    if (lines.length) L.polyline(lines, { color, weight: 2.5, opacity: 0.45, interactive: false }).addTo(group);   // one layer for all rides
    // The ~5 km square the most rides passed through, then about 15 km around it.
    const top = q1(`SELECT CAST(round(c.la * ${CELL} / 0.05) AS INTEGER) x, CAST(round(c.lo * ${CELL} / 0.05) AS INTEGER) y, count(DISTINCT c.activity_id) n
                    FROM route_cells c JOIN activities a ON a.id = c.activity_id WHERE ${where} GROUP BY x, y ORDER BY n DESC LIMIT 1`);
    if (top) m.fitBounds([[top.x * 0.05 - 0.12, top.y * 0.05 - 0.15], [top.x * 0.05 + 0.12, top.y * 0.05 + 0.15]]);
    else if (!m._loaded) m.setView([30, 0], 2);
    document.getElementById("life-note").textContent = lines.length
      ? `${lines.length.toLocaleString()} outdoor ride${lines.length === 1 ? "" : "s"} in this time frame. Click the map to zoom with the scroll wheel or trackpad; zoom out to see everywhere else.`
      : "No outdoor rides in this time frame.";
  };
}

function trendsPage() {
  app.innerHTML = `
    <h1>Trends</h1>
    <div class="toolbar"><select id="range"><option value="52">Last 12 months</option><option value="104">Last 2 years</option>
      <option value="0">All time</option></select>
      <select id="period"><option value="week">By week</option><option value="month">By month</option></select>
      <select id="metric"><option value="hours">Hours</option><option value="dist">Distance</option></select></div>
    <div class="panel"><div class="chart tall clickable"><canvas id="c-weekly"></canvas></div>
      <div class="legend-note">Click a bar to see its rides.</div></div>
    <h2>Everywhere you've ridden</h2>
    <div class="panel"><div id="life-map" class="life-map"></div>
      <div class="legend-note" id="life-note">Every outdoor ride. Click the map to zoom with the scroll wheel or trackpad.</div></div>
    <h2>FTP estimate</h2>
    <div class="panel"><div class="chart"><canvas id="c-ftp"></canvas></div>
      <div class="legend-note">95% of your best 20-minute power in the 90 days before each point. Only rides with power count.</div></div>
    <h2>Best efforts over time</h2>
    <div class="panel"><div class="chart tall"><canvas id="c-bests-time"></canvas></div>
      <div class="legend-note">Best of each month.</div></div>
    <h2>Average cadence</h2>
    <div class="panel"><div class="chart"><canvas id="c-cad"></canvas></div>
      <div class="legend-note">Each month's average over the ride types ticked at the top, weighting each ride by its moving time.</div></div>
    <h2>Best power curve</h2>
    <div class="panel"><div class="chart"><canvas id="c-curve"></canvas></div></div>`;
  const acts = q(`SELECT start_ts, moving_s, distance_m, category FROM activities WHERE ${catSql()} ORDER BY start_ts`);
  if (!acts.length) { app.innerHTML = "<h1>Trends</h1><p class='muted'>No rides selected. Tick a ride type at the top.</p>"; return; }
  const cats = [...new Set(acts.map(r => r.category))];
  const drawLifeMap = lifetimeMap();
  let lastRange = null;
  const drawWeekly = () => {
    charts.filter(c => c.canvas.id === "c-weekly").forEach(c => { c.destroy(); charts.splice(charts.indexOf(c), 1); });
    const weeks = +document.getElementById("range").value, metric = document.getElementById("metric").value;
    const now = weekStart(Date.now() / 1000);
    const first = weeks ? now - (weeks - 1) * 7 * 864e5 : weekStart(acts[0].start_ts);
    const monthly = document.getElementById("period").value === "month";
    localStorage.setItem("trendPeriod", monthly ? "month" : "week");
    if (weeks !== lastRange) { lastRange = weeks; drawLifeMap(weeks ? first / 1000 : 0); drawPower(weeks ? first / 1000 : 0); }   // the map and power charts follow the time frame
    const monthStart = ts => { const d = new Date(ts * 1000); return new Date(d.getFullYear(), d.getMonth(), 1).getTime(); };
    const bucket = monthly ? monthStart : weekStart;
    const keys = [];
    if (monthly) { for (let d = new Date(monthStart(Math.max(first / 1000, acts[0].start_ts))); d <= Date.now(); d.setMonth(d.getMonth() + 1)) keys.push(d.getTime()); }
    else for (let w = first; w <= now; w += 7 * 864e5) keys.push(weekStart(w / 1000 + 43200));
    const idx = Object.fromEntries(keys.map((k, i) => [k, i]));
    const out = Object.fromEntries(cats.map(c => [c, new Array(keys.length).fill(0)]));
    for (const r of acts) {
      const i = idx[bucket(r.start_ts)];
      if (i == null) continue;
      out[r.category][i] += metric === "hours" ? (r.moving_s || 0) / 3600 : (r.distance_m || 0) / (imperial ? 1609.344 : 1000);
    }
    const round = v => Math.round(v * 10) / 10;
    lineChart(document.getElementById("c-weekly"), [
      ...cats.map(c => ({ label: catLabel(c), data: out[c].map(round), backgroundColor: css("--" + c) || css("--muted"), stack: "s" })),
    ], { type: "bar", labels: keys.map(k => monthly ? new Date(k).toLocaleDateString(undefined, { month: "short", year: "numeric" }) : "Week of " + ymd(k)),
         zero: true, yTitle: (metric === "hours" ? "hours" : fmt.distU()) + (monthly ? " per month" : " per week"),
         tooltip: { filter: it => it.parsed.y > 0, callbacks: { footer: its => "Total: " + its.reduce((t, i) => t + i.parsed.y, 0).toLocaleString(undefined, { maximumFractionDigits: 1 }) } },
         x: { stacked: true, ticks: { maxTicksLimit: 14 } }, y: { stacked: true },
         // Click a bar: the rides in that week or month.
         onClick: (e, els, chart) => {
           const i = els.length ? els[0].index : chart.scales.x.getValueForPixel(e.x);
           if (i == null || i < 0 || i >= keys.length) return;
           const end = monthly ? new Date(new Date(keys[i]).setMonth(new Date(keys[i]).getMonth() + 1)).getTime() : new Date(new Date(keys[i]).setDate(new Date(keys[i]).getDate() + 7)).getTime();
           location.hash = `#/rides/${Math.round(keys[i] / 1000)}/${Math.round(end / 1000)}`;
         } });
  };
  document.getElementById("period").value = localStorage.getItem("trendPeriod") || "week";
  document.getElementById("period").oninput = drawWeekly;
  document.getElementById("range").oninput = drawWeekly;
  document.getElementById("metric").oninput = drawWeekly;
  drawWeekly();


  // Power charts for the time frame: best power curve, FTP estimate and monthly bests. The last two
  // share one time axis (same start, end and left edge), so their dates line up.
  function drawPower(since) {
    charts.filter(c => ["c-curve", "c-ftp", "c-bests-time", "c-cad"].includes(c.canvas.id)).forEach(c => { c.destroy(); charts.splice(charts.indexOf(c), 1); });
    const nowMs = Date.now();
    const b20 = q(`SELECT a.start_ts, b.watts FROM power_bests b JOIN activities a ON a.id = b.activity_id
                   WHERE b.duration_s = 1200 AND ${catSql("a.")} ORDER BY a.start_ts`);
    const firstPower = q(`SELECT min(a.start_ts) t FROM activities a WHERE ${catSql("a.")}
        AND (avg_cadence > 0 OR EXISTS (SELECT 1 FROM power_bests b WHERE b.activity_id = a.id))`)[0]?.t;
    if (firstPower == null) return;
    const from = Math.max(since, firstPower) * 1000;
    const timeAxis = { type: "linear", min: from, max: nowMs, ticks: { callback: v => ymd(v), maxTicksLimit: 10 } };
    const yWidth = { afterFit: sc => { sc.width = 56; } };

    // Best power curve: this time frame against all time
    const curve = s => Object.fromEntries(q(`SELECT duration_s, max(watts) w FROM power_bests b JOIN activities a ON a.id = b.activity_id
        WHERE a.start_ts >= ? AND ${catSql("a.")} GROUP BY duration_s`, [s]).map(r => [r.duration_s, Math.round(r.w)]));
    const durs = q(`SELECT DISTINCT duration_s d FROM power_bests b JOIN activities a ON a.id = b.activity_id WHERE ${catSql("a.")} ORDER BY d`).map(r => r.d);
    const all = curve(0), cur = since ? curve(since) : null;
    const label = document.getElementById("range").selectedOptions[0].textContent;
    lineChart(document.getElementById("c-curve"), [
      { label: "All time", data: durs.map(d => all[d] ?? null), borderColor: css("--muted"), backgroundColor: css("--muted") },
      ...(cur ? [{ label, data: durs.map(d => cur[d] ?? null), borderColor: css("--power"), backgroundColor: css("--power") }] : []),
    ], { labels: durs.map(fmt.durLabel), points: true, yTitle: "W" });

    // FTP estimate: every 7 days
    const pts = [];
    for (let t = from / 1000; t <= nowMs / 1000; t += 7 * 86400) {
      const win = b20.filter(r => r.start_ts <= t && r.start_ts > t - 90 * 86400);
      if (win.length) pts.push({ x: t * 1000, y: Math.round(0.95 * Math.max(...win.map(r => r.watts))) });
    }
    lineChart(document.getElementById("c-ftp"), [{ label: "FTP estimate (W)", data: pts, borderColor: css("--power"), backgroundColor: css("--power"), stepped: true }],
      { parsing: false, x: timeAxis, yTitle: "W", y: yWidth, tooltip: { callbacks: { title: it => ymd(it[0].parsed.x) } } });

    // Best of each month for 5s / 1m / 5m / 20m, placed mid-month on the same time axis
    const monthly = q(`SELECT strftime('%Y-%m', a.start_ts, 'unixepoch', 'localtime') m, b.duration_s d, max(b.watts) w
        FROM power_bests b JOIN activities a ON a.id = b.activity_id WHERE b.duration_s IN (5, 60, 300, 1200) AND ${catSql("a.")}
        AND a.start_ts >= ? GROUP BY m, d ORDER BY m`, [from / 1000]);
    const mid = m => { const [y, mo] = m.split("-").map(Number); return new Date(y, mo - 1, 15).getTime(); };

    // Average cadence by month over the ticked ride types, on the same time axis
    const cadRows = q(`SELECT strftime('%Y-%m', start_ts, 'unixepoch', 'localtime') m,
        sum(avg_cadence * moving_s) / sum(moving_s) v FROM activities
        WHERE avg_cadence > 0 AND moving_s > 0 AND start_ts >= ? AND ${catSql()} GROUP BY m ORDER BY m`, [from / 1000]);
    lineChart(document.getElementById("c-cad"), [{
      label: "Average cadence", borderColor: css("--cad"), backgroundColor: css("--cad"),
      data: cadRows.map(r => ({ x: mid(r.m), y: Math.round(r.v) })),
    }], { parsing: false, points: true, yTitle: "rpm", x: timeAxis, y: yWidth,
           tooltip: { mode: "nearest", intersect: false, callbacks: { title: it => new Date(it[0].parsed.x).toLocaleDateString(undefined, { month: "long", year: "numeric" }) } } });
    const colors = { 5: css("--hr"), 60: css("--accent"), 300: css("--cad"), 1200: css("--power") };
    lineChart(document.getElementById("c-bests-time"), [5, 60, 300, 1200].map(d => ({
      label: fmt.durLabel(d), borderColor: colors[d], backgroundColor: colors[d],
      data: monthly.filter(r => r.d === d).map(r => ({ x: mid(r.m), y: Math.round(r.w) })),
    })), { parsing: false, points: true, yTitle: "W", x: timeAxis, y: Object.assign({ type: "logarithmic" }, yWidth),
           tooltip: { mode: "nearest", intersect: false, callbacks: { title: it => new Date(it[0].parsed.x).toLocaleDateString(undefined, { month: "long", year: "numeric" }) } } });
  }
}

// ------------------------------------------------------------ near a place
// A "Near a place…" box: towns from OpenStreetMap drop down as you type; tick one or more and the
// page lists what's near any ticked place. Each ticked place stays on its own row, to untick.
function km(la1, lo1, la2, lo2) {
  const r = Math.PI / 180, a = Math.sin((la2 - la1) * r / 2) ** 2 + Math.cos(la1 * r) * Math.cos(la2 * r) * Math.sin((lo2 - lo1) * r / 2) ** 2;
  return 12742 * Math.asin(Math.sqrt(a));
}
const placeBoxHtml = id => `<span id="${id}-near-box"><span class="near-wrap"><input id="${id}-near" type="search" placeholder="Near a place…" size="22" autocomplete="off"><div id="${id}-near-list" class="dropdown" hidden></div></span>
  <select id="${id}-radius">${[1, 2, 5, 10, 25].map(r => `<option value="${r}">within ${r} ${imperial ? "mi" : "km"}</option>`).join("")}</select></span>`;
// count(place, radiusKm) -> how many things are near it, shown in the list; onChange() redraws the page.
function placePicker(id, { saved = [], radius = 5, home, count, noun, onChange }) {
  const picker = { places: Array.isArray(saved) ? saved : [] };
  const $ = s => document.getElementById(id + s);
  const list = $("-near-list"), box = $("-near"), chips = $("-near-at");
  $("-radius").value = radius;
  picker.radiusKm = () => +$("-radius").value * (imperial ? 1.609344 : 1);
  picker.radius = () => +$("-radius").value;
  const isOn = p => picker.places.some(n => n.label === p.label);
  const toggle = async p => {
    if (isOn(p)) { picker.places = picker.places.filter(n => n.label !== p.label); return changed(); }
    if (p.kind === "road" && !p.points) {   // fetch the road's shape first
      p.loading = true; picker.places = [...picker.places, p]; drawChips();
      const r = await fetch(`/api/road?name=${encodeURIComponent(p.name)}&city=${encodeURIComponent(p.city || "")}&state=${encodeURIComponent(p.state || "")}`)
        .then(r => r.json()).catch(e => ({ error: String(e) }));
      delete p.loading;
      if (!r.points?.length) { picker.places = picker.places.filter(n => n !== p); drawChips(); return say(r.error || `Couldn't find the shape of ${p.name}.`, "error"); }
      p.points = r.points;
      picker.places = picker.places.filter(n => n !== p);
    }
    picker.places = [...picker.places, p]; changed();
  };
  let shown = [], timer, asked = "";
  const drawList = () => {
    list.innerHTML = shown.map((p, i) => {
      const n = p.kind === "road" && !p.points ? 0 : count(p, picker.radiusKm());
      return `<label class="opt"><span><input type="checkbox" data-i="${i}" ${isOn(p) ? "checked" : ""}> ${esc(p.label)}</span>
        <span class="muted">${n ? n.toLocaleString() + " " + noun + (n === 1 ? "" : "s") : p.kind === "road" ? "road" : ""}</span></label>`;
    }).join("") || `<div class="opt muted">No towns match</div>`;
    list.hidden = false;
  };
  const drawChips = () => {
    chips.innerHTML = picker.places.map((p, i) => `<label class="chip"><input type="checkbox" checked data-i="${i}" ${p.loading ? "disabled" : ""}> ${p.kind === "road" ? "On " : ""}${esc(p.label.split(",").slice(0, 2).join(","))}${p.loading ? " (loading…)" : ""}</label>`).join(" ") +
      (picker.places.length > 1 ? ` <button class="chip-clear" type="button">Unselect all</button>` : "");
  };
  const changed = () => { drawChips(); if (!list.hidden) drawList(); onChange(); };
  chips.onclick = e => { if (e.target.closest(".chip-clear")) { picker.places = []; changed(); } };
  chips.onchange = e => { const i = e.target.dataset.i; if (i != null) toggle(picker.places[+i]); };
  $("-radius").oninput = changed;
  const suggest = async () => {
    const text = box.value.trim();
    if (text.length < 2) { list.hidden = true; return; }
    asked = text;
    const r = await fetch(`/api/place?q=${encodeURIComponent(text)}${home ? `&lat=${home.lat.toFixed(3)}&lon=${home.lon.toFixed(3)}` : ""}`)
      .then(r => r.json()).catch(e => ({ error: String(e) }));
    if (asked !== text) return;   // a newer search is on its way
    // Places you ride first (roads come with no count until ticked, so they keep Photon's order, nearest first).
    shown = (r.places || []).map(p => [p.kind === "road" ? 0.5 : count(p, picker.radiusKm()) > 0 ? 1 : 0, p]).sort((a, b) => b[0] - a[0]).map(([, p]) => p);
    drawList();
  };
  box.oninput = () => { clearTimeout(timer); timer = setTimeout(suggest, 250); };
  box.onfocus = () => { if (shown.length && box.value.trim()) drawList(); };
  box.onkeydown = e => { if (e.key === "Escape") list.hidden = true; };
  list.onmousedown = e => e.preventDefault();   // keep the box focused while ticking
  list.onchange = e => { const i = e.target.dataset.i; if (i != null) toggle(shown[+i]); };
  if (window.closeNear) document.removeEventListener("mousedown", window.closeNear);   // from an earlier page
  window.closeNear = e => { if (!e.target.closest(".near-wrap")) list.hidden = true; };
  document.addEventListener("mousedown", window.closeNear);
  drawChips();
  return picker;
}
const median = a => a.slice().sort((x, y) => x - y)[Math.floor(a.length / 2)];

// ------------------------------------------------------------ segments
function segmentsPage() {
  // Like everywhere else, only rides of the kinds ticked at the top count: a segment shows when you
  // have ridden it on one of them, with its efforts, best and last ride from those rides only.
  const shown = `JOIN segment_efforts e ON e.segment_id = s.id JOIN activities a ON a.id = e.activity_id AND ${catSql("a.")}`;
  const worlds = q(`SELECT DISTINCT s.world FROM segments s ${shown} ORDER BY s.world = 'outdoor' DESC, s.world`).map(r => r.world);
  const hasPortal = !!q1(`SELECT 1 x FROM segments s ${shown} WHERE s.name LIKE '%Climb Portal%' LIMIT 1`);
  app.innerHTML = `
    <h1>Segments</h1>
    <div class="sub">Zwift's own KOM climbs and every Climb Portal climb you have ridden, plus climbs and sprints found on routes you have ridden more than once. Click a column header to sort.</div>
    <div class="toolbar">
      ${placeMenu("s-world", hasPortal ? [...worlds, "portal"] : worlds)}
      <select id="s-kind"><option value="">All types</option><option value="climb">Climbs</option><option value="descent">Descents</option><option value="sprint">Sprints</option></select>
      <input id="s-text" type="search" placeholder="Search segments" size="22">
      ${placeBoxHtml("s")}

      <span class="count" id="s-count"></span>
    </div>
    <div id="s-near-at" class="near-chips"></div>
    <div class="scroll"><table><thead><tr><th>Segment</th><th></th><th class="num">Distance</th><th class="num">Grade</th>
      <th class="num">Efforts</th><th class="num">Best</th><th class="num">Last ridden</th></tr></thead><tbody id="s-rows"></tbody></table></div>`;
  const saved = JSON.parse(sessionStorage.getItem("segFilter") || "{}");
  if (saved.kind) document.getElementById("s-kind").value = saved.kind;
  if (saved.text) document.getElementById("s-text").value = saved.text;
  // A segment is on a road when most of it is within 60 m of the road.
  const segLines = {};
  const onRoad = (p, s) => {
    const line = segLines[s.id] ||= JSON.parse(s.polyline || "[]");
    if (!line.length) return false;
    const near = line.filter(([la, lo]) => p.points.some(([a, b]) => Math.abs(a - la) < 0.001 && km(a, b, la, lo) < 0.06)).length;
    return near >= 0.6 * line.length;
  };
  const awayFrom = (p, la, lo, la2, lo2, s) => p.kind === "road" ? (s && onRoad(p, s) ? 0 : Infinity)
    : Math.min(km(p.lat, p.lon, la, lo), km(p.lat, p.lon, la2, lo2));
  const outdoorSegs = q("SELECT id, polyline, start_lat, start_lon, end_lat, end_lon FROM segments WHERE world = 'outdoor'");
  const picker = placePicker("s", {
    saved: saved.near, radius: saved.radius || 5, noun: "segment", onChange: () => render(),
    home: outdoorSegs.length ? { lat: median(outdoorSegs.map(x => x.start_lat)), lon: median(outdoorSegs.map(x => x.start_lon)) } : null,   // bias to where you ride
    count: (p, r) => p.kind === "road" ? outdoorSegs.filter(x => onRoad(p, x)).length : outdoorSegs.filter(x => awayFrom(p, x.start_lat, x.start_lon, x.end_lat, x.end_lon) <= r).length });
  const render = () => {
    const near = picker.places;
    const picked = placePicked("s-world"), world = near.length ? "outdoor" : picked, kind = document.getElementById("s-kind").value,
      text = document.getElementById("s-text").value.trim(), radius = picker.radius();
    sessionStorage.setItem("segFilter", JSON.stringify({ kind, text, near, radius }));
    document.getElementById("s-near-box").hidden = world !== "outdoor" && !(world === "" && worlds.includes("outdoor"));

    // A search looks through every world; the world menu applies when the box is empty.
    document.getElementById("s-world").disabled = !!text || near.length > 0;
    const where = [], p = [];
    if (text) { where.push("s.name LIKE ?"); p.push(`%${text}%`); }
    else if (world === "portal") where.push("s.name LIKE '%Climb Portal%'");
    else if (world) { where.push("s.world = ? AND s.name NOT LIKE '%Climb Portal%'"); p.push(world); }   // portal climbs live under Climb Portal
    if (kind) { where.push("(s.kind = ? OR s.kind = 'custom')"); p.push(kind); }
    if (!where.length) where.push("1");
    let rows = q(`SELECT s.*, count(*) efforts, min(e.elapsed_s) best, max(a.start_ts) last FROM segments s ${shown}
        WHERE ${where.join(" AND ")} GROUP BY s.id
        ORDER BY s.origin = 'named' DESC, efforts DESC, s.id`, p)
      .map(s => near.length ? Object.assign(s, { away: Math.min(...near.map(p => awayFrom(p, s.start_lat, s.start_lon, s.end_lat, s.end_lon, s))) }) : s)
      .filter(s => !near.length || s.away <= radius * (imperial ? 1.609344 : 1));
    if (near.length) rows.sort((a, b) => a.away - b.away);
    document.getElementById("s-count").textContent = `${rows.length.toLocaleString()} segment${rows.length === 1 ? "" : "s"}`;
    document.getElementById("s-rows").innerHTML = rows.map(s => `<tr data-id="${s.id}"><td class="title">${esc(s.name)}${(text || world === "portal" || !world) && !s.name.includes("Climb Portal") ? ` <span class="muted">· ${esc(placeLabel(s.world))}</span>` : ""}${near.length && !(s.away === 0 && near.some(p => p.kind === "road")) ? ` <span class="muted">· ${(s.away / (imperial ? 1.609344 : 1)).toFixed(1)} ${imperial ? "mi" : "km"} away</span>` : ""}</td>
      <td><span class="badge ${s.kind}">${s.kind}</span></td><td class="num">${fmt.dist(s.distance_m)} ${fmt.distU()}</td>
      <td class="num">${s.avg_grade == null ? "–" : s.avg_grade.toFixed(1) + "%"}</td><td class="num">${s.efforts}</td>
      <td class="num">${fmt.dur(s.best)}</td><td class="num">${fmt.date(s.last)}</td></tr>`).join("");
  };
  document.getElementById("s-world").oninput = render;
  document.getElementById("s-kind").oninput = render;
  document.getElementById("s-text").oninput = render;
  document.getElementById("s-rows").onclick = e => { const tr = e.target.closest("tr"); if (tr) location.hash = "#/segment/" + tr.dataset.id; };
  render();
}

function segmentPage(id) {
  const s = q1("SELECT * FROM segments WHERE id = ?", [id]);
  if (!s) { app.innerHTML = "<p>Segment not found. Segment numbers change when segments are rebuilt.</p>"; return; }
  // Efforts from the kinds of ride ticked at the top, ranked among themselves.
  const efforts = q(`SELECT e.*, a.start_ts, a.title FROM segment_efforts e JOIN activities a ON a.id = e.activity_id
                     WHERE e.segment_id = ? AND ${catSql("a.")} ORDER BY a.start_ts DESC`, [id]);
  [...efforts].sort((x, y) => x.elapsed_s - y.elapsed_s).forEach((e, i) => { e.rank = i + 1; });
  const best = efforts.reduce((b, e) => e.elapsed_s < b.elapsed_s ? e : b, efforts[0]);
  // Longer segments this one sits inside, and shorter ones inside it (same kind, ridden together).
  const family = sql => q(`SELECT s.id, s.name, s.distance_m, s.avg_grade, avg(b.start_t - a.start_t) pos FROM segment_efforts a
      JOIN segment_efforts b ON b.activity_id = a.activity_id AND b.segment_id <> a.segment_id AND ${sql}
      JOIN segments s ON s.id = b.segment_id WHERE a.segment_id = ? AND s.kind = ? GROUP BY s.id ORDER BY pos`, [id, s.kind]);
  const parents = family("b.start_t <= a.start_t AND b.end_t >= a.end_t AND b.end_t - b.start_t > a.end_t - a.start_t");
  const subs = family("b.start_t >= a.start_t AND b.end_t <= a.end_t AND b.end_t - b.start_t < a.end_t - a.start_t");
  const segLink = x => `<a href="#/segment/${x.id}">${esc(x.name)}</a> <span class="muted">${fmt.dist(x.distance_m)} ${fmt.distU()}${x.avg_grade == null ? "" : " · " + x.avg_grade.toFixed(1) + "%"}</span>`;
  app.innerHTML = `
    <h1>${esc(s.name)}</h1>
    <div class="sub"><span class="badge ${s.kind}">${s.kind}</span> ${esc(s.world === "outdoor" ? "Outdoor" : "Zwift · " + s.world.replace(/-/g, " ").replace(/\b\w/g, c => c.toUpperCase()))}
      · ${s.origin === "named" ? "named segment" : "found automatically"}</div>
    <div class="stats">
      <div class="stat"><b>${fmt.dist(s.distance_m)} ${fmt.distU()}</b><span>Distance</span></div>
      <div class="stat"><b>${s.avg_grade == null ? "–" : s.avg_grade.toFixed(1) + "%"}</b><span>Avg grade</span></div>
      <div class="stat"><b>${fmt.elev(s.elev_gain_m)} ${fmt.elevU()}</b><span>Elevation gain</span></div>
      <div class="stat"><b>${efforts.length}</b><span>Efforts</span></div>
      <div class="stat"><b>${best ? fmt.dur(best.elapsed_s) : "–"}</b><span>Best time</span></div>
    </div>
    ${parents.length ? `<div class="seg-family"><b>Part of</b><span>${parents.map(segLink).join("<br>")}</span></div>` : ""}
    ${subs.length ? `<div class="seg-family"><b>Includes</b><span>${subs.map(segLink).join("<br>")}</span></div>` : ""}
    <div id="map" class="map"></div>
    ${(s.kind === "climb" || s.kind === "descent") && best ? `<h2>Elevation profile</h2>
    <div class="panel"><div class="readout" id="p-readout">Hover the profile or the route on the map to see the gradient there.</div>
      <div class="chart profile"><canvas id="c-prof"></canvas></div>
      <div class="grade-key">${GRADE_BANDS.map(([g, c], i) => `<span><i style="background:${c}"></i>${!i ? "under " + g + "%" : g === Infinity ? GRADE_BANDS[i - 1][0] + "%+" : GRADE_BANDS[i - 1][0] + "–" + g + "%"}</span>`).join("")}</div></div>` : ""}
    <h2>Time on this segment</h2>
    <div class="panel"><div class="chart"><canvas id="c-seg"></canvas></div></div>
    <h2>All efforts</h2>
    <div class="scroll"><table><thead><tr><th>Date</th><th>Ride</th><th class="num">Time</th><th class="num">Speed</th>
      <th class="num">Avg W</th><th class="num">HR</th><th class="num">Cadence</th><th class="num">Rank</th></tr></thead><tbody id="e-rows">
      ${efforts.map(e => `<tr data-id="${e.activity_id}"><td>${fmt.date(e.start_ts)}</td><td class="title">${esc(e.title)}</td>
        <td class="num">${fmt.dur(e.elapsed_s)}</td><td class="num">${fmt.speed(e.avg_speed)} ${fmt.speedU()}</td>
        <td class="num">${fmt.int(e.avg_power)}</td><td class="num">${fmt.int(e.avg_hr)}</td><td class="num">${fmt.int(e.avg_cadence)}</td>
        <td class="num" data-sort="${e.rank}">${e.rank === 1 ? '<span class="badge pr">PR</span>' : e.rank}</td></tr>`).join("")}</tbody></table></div>
    <p class="legend-note">To give this segment a name, add it to <code>${s.world === "outdoor" ? "iCloud Drive › Rides › my-segments.json" : "segments.json"}</code> with
      <code>"world": "${esc(s.world)}", "start": [${s.start_lat.toFixed(6)}, ${s.start_lon.toFixed(6)}], "end": [${s.end_lat.toFixed(6)}, ${s.end_lon.toFixed(6)}]</code>
      and run <code>./ride.py rebuild-segments</code>.</p>`;
  drawMap(document.getElementById("map"), [{ pts: JSON.parse(s.polyline), color: css("--accent"), weight: 5, arrows: true }], s.world);
  if ((s.kind === "climb" || s.kind === "descent") && best) climbProfile(s, best);
  const chron = [...efforts].reverse();
  lineChart(document.getElementById("c-seg"), [{ label: "Time", data: chron.map(e => ({ x: e.start_ts * 1000, y: e.elapsed_s })),
      borderColor: css("--accent"), backgroundColor: css("--accent"), showLine: false }],
    { parsing: false, points: true, x: { type: "linear", ticks: { callback: v => ymd(v), maxTicksLimit: 8 } },
      y: { reverse: true, ticks: { callback: v => fmt.dur(v) } },
      tooltip: { callbacks: { title: it => ymd(it[0].parsed.x), label: it => fmt.dur(it.parsed.y) } } });
  document.getElementById("e-rows").onclick = e => { const tr = e.target.closest("tr"); if (tr) location.hash = "#/ride/" + tr.dataset.id; };
}

// Gradient colours for climb and descent profiles: [upper bound of |grade| %, colour].
const GRADE_BANDS = [[3, "#8cc084"], [6, "#e6c34a"], [9, "#ec8f3a"], [12, "#d9472f"], [Infinity, "#8e1f2a"]];
const gradeColor = g => (GRADE_BANDS.find(([b]) => Math.abs(g) < b) || GRADE_BANDS[GRADE_BANDS.length - 1])[1];

// Elevation profile of a climb (from its fastest effort), coloured by gradient. Hovering the
// profile or the route on the map shows distance, elevation and the gradient at that spot.
function climbProfile(s, best) {
  const recs = qRecords(`SELECT lat_e6, lon_e6, alt_dm, dist_m FROM records WHERE activity_id = ? AND t BETWEEN ? AND ?
                  AND alt_dm IS NOT NULL AND dist_m IS NOT NULL ORDER BY t`, [best.activity_id, best.start_t, best.end_t]);
  if (recs.length < 5) { document.getElementById("c-prof").closest(".panel").remove(); return; }
  const d0 = recs[0].dist_m, D = recs.map(r => r.dist_m - d0), A = recs.map(r => r.alt_dm / 10);
  const len = D[D.length - 1], w = Math.min(200, Math.max(60, len / 40));   // gradient window (m)
  const G = D.map((d, i) => {
    let j0 = i, j1 = i;
    while (j0 > 0 && d - D[j0 - 1] <= w / 2) j0--;
    while (j1 < D.length - 1 && D[j1 + 1] - d <= w / 2) j1++;
    return D[j1] > D[j0] ? 100 * (A[j1] - A[j0]) / (D[j1] - D[j0]) : 0;
  });
  const step = Math.max(1, Math.ceil(recs.length / 600));
  const idx = recs.map((_, i) => i).filter(i => i % step === 0 || i === recs.length - 1);
  const { dk, ak } = profileUnits();
  // Colour by the average gradient of each stretch (about 1/50 of the climb), so it reads as bands, not noise.
  const band = Math.max(100, len / 50), bandG = d => {
    const a = Math.floor(d / band) * band, b = Math.min(len, a + band);
    const at = x => { const j = D.findIndex(v => v >= x); return j < 0 ? A[A.length - 1] : A[j]; };
    return b > a ? 100 * (at(b) - at(a)) / (b - a) : 0;
  };
  // The profile comes from the fastest ride, but the map draws the segment's own line: put the dot on
  // that line, at the same share of the way along, so it sits exactly on what you see.
  const line = JSON.parse(s.polyline || "[]"), cum = [0];
  for (let k = 1; k < line.length; k++) cum.push(cum[k - 1] + km(...line[k - 1], ...line[k]));
  const along = f => {
    if (line.length < 2) return null;
    const t = f * cum[cum.length - 1]; let k = 1;
    while (k < cum.length - 1 && cum[k] < t) k++;
    const u = cum[k] > cum[k - 1] ? Math.min(1, Math.max(0, (t - cum[k - 1]) / (cum[k] - cum[k - 1]))) : 0;
    return [line[k - 1][0] + u * (line[k][0] - line[k - 1][0]), line[k - 1][1] + u * (line[k][1] - line[k - 1][1])];
  };
  const pts = idx.map(i => ({ x: D[i] * dk, y: A[i] * ak, g: G[i], bg: bandG(D[i]),
    ll: along(len ? D[i] / len : 0) || [recs[i].lat_e6 / 1e6, recs[i].lon_e6 / 1e6] }));
  let hover = null, dot = null;
  const readout = document.getElementById("p-readout");
  const cross = { id: "cross", afterDatasetsDraw(c) {
    if (hover == null) return;
    const x = c.scales.x.getPixelForValue(pts[hover].x), { top, bottom } = c.chartArea, ctx = c.ctx;
    ctx.save(); ctx.strokeStyle = css("--text"); ctx.globalAlpha = 0.5; ctx.beginPath(); ctx.moveTo(x, top); ctx.lineTo(x, bottom); ctx.stroke();
    ctx.globalAlpha = 1; ctx.fillStyle = css("--text"); ctx.strokeStyle = "#fff"; ctx.lineWidth = 2.5; ctx.shadowColor = "rgba(0,0,0,.45)"; ctx.shadowBlur = 4;
    ctx.beginPath(); ctx.arc(x, c.scales.y.getPixelForValue(pts[hover].y), 7, 0, 7); ctx.fill(); ctx.stroke(); ctx.restore();
  } };
  const c = new Chart(document.getElementById("c-prof"), {
    type: "line",
    data: { datasets: [{ data: pts, fill: "start", pointRadius: 0, borderWidth: 2, tension: 0.2,
      segment: { borderColor: x => gradeColor(pts[x.p1DataIndex].bg), backgroundColor: x => gradeColor(pts[x.p1DataIndex].bg) + "aa" } }] },
    options: { animation: false, responsive: true, maintainAspectRatio: false, parsing: false,
      plugins: { legend: { display: false }, tooltip: { enabled: false } }, events: [],
      scales: { x: { type: "linear", min: 0, max: pts[pts.length - 1].x, ticks: { callback: v => v.toFixed(pts[pts.length - 1].x < 1 ? 2 : 1) + " " + fmt.distU(), maxTicksLimit: 8 } },
                y: { min: Math.floor(Math.min(...pts.map(p => p.y))), grace: "5%", ticks: { callback: v => Math.round(v).toLocaleString() + " " + fmt.elevU(), maxTicksLimit: 6 } } } },
    plugins: [cross],
  });
  charts.push(c);
  const show = i => {
    hover = i;
    if (i == null) { if (dot) { dot.remove(); dot = null; } c.draw(); return; }
    const p = pts[i];
    readout.innerHTML = `<b>${p.g.toFixed(1)}%</b> gradient · ${p.x.toFixed(2)} ${fmt.distU()} in · ${Math.round(p.y).toLocaleString()} ${fmt.elevU()}`;
    if (!dot) dot = hoverDot(p.ll, css("--text")).addTo(map);
    dot.setLatLng(p.ll);
    c.draw();
  };
  const nearestX = x => { let b = 0; pts.forEach((p, i) => { if (Math.abs(p.x - x) < Math.abs(pts[b].x - x)) b = i; }); return b; };
  c.canvas.addEventListener("mousemove", e => show(nearestX(c.scales.x.getValueForPixel(e.offsetX))));
  c.canvas.addEventListener("mouseleave", () => show(null));
  map.on("mousemove", e => {
    const at = map.latLngToContainerPoint(e.latlng);
    let b = -1, bd = 30;   // within 30 px of the route
    pts.forEach((p, i) => { const d = at.distanceTo(map.latLngToContainerPoint(p.ll)); if (d < bd) { bd = d; b = i; } });
    show(b < 0 ? null : b);
  });
  map.on("mouseout", () => show(null));
}

load().catch(e => { app.innerHTML = `<p class="loading">${esc(e.message)}</p>`; console.error(e); });

// ------------------------------------------------------------ sortable tables
// Click any column header: ascending, then descending, then back to the table's own order.
// Works on every table; when a table's rows are redrawn (filters) the chosen sort is kept.
function cellKey(td) {
  if (td?.dataset.sort !== undefined) return td.dataset.sort === "" ? null : +td.dataset.sort;
  const t = (td?.innerText || "").trim();
  if (!t || t === "–" || t === "-") return null;
  if (/^\d+:\d{2}(:\d{2})?$/.test(t)) return t.split(":").reduce((a, x) => a * 60 + +x, 0);
  if (/^[A-Z][a-z]{2} \d{1,2}, \d{4}/.test(t)) return Date.parse(t.replace(/ at .*/, "").replace(/ ·.*/, ""));
  const n = t.replace(/^PR\s+/, "").match(/^[-+]?[\d,]*\.?\d+/);
  if (n) return parseFloat(n[0].replace(/,/g, ""));
  return t.toLowerCase();
}
function applySort(table) {
  const tbody = table.tBodies[0], th = table.querySelector("thead th[data-dir]");
  if (!tbody) return;
  const rows = [...tbody.rows];
  rows.forEach((r, i) => { if (r.dataset.i === undefined) r.dataset.i = i; });
  let order;
  if (!th) order = rows.sort((a, b) => a.dataset.i - b.dataset.i);
  else {
    const col = th.cellIndex, dir = th.dataset.dir === "asc" ? 1 : -1;
    const keyed = rows.map(r => [r, cellKey(r.cells[col])]);
    // A column is numeric when its values are mostly numbers; stray words (a badge, "n/a") sort last.
    const vals = keyed.filter(([, k]) => k !== null);
    const numeric = vals.length > 0 && vals.filter(([, k]) => typeof k === "number").length >= 0.8 * vals.length;
    if (numeric) keyed.forEach(kv => { if (typeof kv[1] !== "number") kv[1] = null; });
    order = keyed.sort(([ra, a], [rb, b]) => {
      if (a === null || b === null) return (a === null) - (b === null) || ra.dataset.i - rb.dataset.i;  // blanks last
      if (!numeric) { a = String(a); b = String(b); }
      return (numeric ? a - b : a.localeCompare(b)) * dir || ra.dataset.i - rb.dataset.i;
    }).map(([r]) => r);
  }
  tbody.append(...order);
}
// The chosen sort is remembered per page and table, so going Back to a list keeps it.
const sortKey = table => "sort:" + (location.hash || "#/").replace(/\/\d+\/\d+$/, "") + ":" +
  [...document.querySelectorAll("#app table")].indexOf(table);
document.addEventListener("click", e => {
  const th = e.target.closest("thead th");
  if (!th) return;
  const table = th.closest("table"), was = th.dataset.dir;
  table.querySelectorAll("thead th[data-dir]").forEach(h => delete h.dataset.dir);
  if (!was) th.dataset.dir = "asc"; else if (was === "asc") th.dataset.dir = "desc";
  if (th.dataset.dir) sessionStorage.setItem(sortKey(table), JSON.stringify([th.cellIndex, th.dataset.dir]));
  else sessionStorage.removeItem(sortKey(table));
  applySort(table);
});
function restoreSort(table) {
  table.dataset.restored = 1;
  const saved = JSON.parse(sessionStorage.getItem(sortKey(table)) || "null");
  const th = saved && table.tHead?.rows[0]?.cells[saved[0]];
  if (th) { th.dataset.dir = saved[1]; applySort(table); }
}
new MutationObserver(muts => {
  for (const m of muts) {
    const table = m.target.closest?.("table");
    if (table && !table.dataset.restored && table.tBodies[0]?.rows.length) restoreSort(table);
    else if (table && table.querySelector("thead th[data-dir]") && [...(table.tBodies[0]?.rows || [])].some(r => r.dataset.i === undefined))
      applySort(table);
    for (const n of m.addedNodes) if (n.querySelectorAll)
      for (const t of n.matches?.("table") ? [n] : n.querySelectorAll("table"))
        if (!t.dataset.restored && t.tBodies[0]?.rows.length) restoreSort(t);
  }
}).observe(document.getElementById("app"), { childList: true, subtree: true });

// ------------------------------------------------------------ route planner
// Click the map to add points; each stretch between two points is routed by BRouter (brouter.de,
// OpenStreetMap data), which prefers bike paths and quiet roads, and returns the height of every
// point and the road's OpenStreetMap tags, which say whether it's paved. The plan is kept between visits.
const PLAN_PROFILES = [["trekking", "Bike paths and quiet roads"], ["fastbike-lowtraffic", "Road bike, quiet roads"],
  ["safety", "Safest (most bike paths)"], ["gravel", "Gravel"]];
// Each step of a route is "road" or "trail" (bike paths, rail trails, footpaths, tracks), and paved,
// unpaved or of unknown surface: colour says road or trail, the line's pattern says the surface.
const WAYS = { road: ["Road", () => css("--accent")], trail: ["Trail / bike path", () => "#1f8a3b"] };
const SURFS = { paved: ["paved", null], unpaved: ["unpaved", "7 6"], unknown: ["surface unknown", "1 7"] };
const wayOf = key => key.split("-")[0], surfOf = key => key.split("-")[1];
const lineSwatch = key => `<svg width="30" height="10"><line x1="2" y1="5" x2="28" y2="5" stroke="${WAYS[wayOf(key)][1]()}" stroke-width="4"
  ${SURFS[surfOf(key)][1] ? `stroke-dasharray="${SURFS[surfOf(key)][1]}"` : ""} stroke-linecap="${surfOf(key) === "unknown" ? "round" : "butt"}"/></svg>`;
const PAVED_RE = /^(asphalt|paved|concrete(:.*)?|paving_stones|sett|chipseal|metal|wood|bricks)$/;
const UNPAVED_RE = /^(unpaved|gravel|fine_gravel|compacted|dirt|earth|ground|grass|grass_paver|sand|mud|pebblestone|woodchips|rock)$/;
function surfaceOf(tags) {   // "road-paved", "trail-unpaved", …
  const h = /(?:^| )highway=(\S+)/.exec(tags)?.[1];
  const way = ["cycleway", "path", "footway", "bridleway", "track", "pedestrian", "steps"].includes(h) ? "trail" : "road";
  const s = /(?:^| )surface=(\S+)/.exec(tags)?.[1];
  let surf;
  if (s) surf = PAVED_RE.test(s) ? "paved" : UNPAVED_RE.test(s) ? "unpaved" : "unknown";
  else if (!h) surf = "unknown";                                   // no surface tag: go by the kind of way
  else if (h === "track") surf = /tracktype=grade1/.test(tags) ? "paved" : "unpaved";
  else if (["path", "bridleway", "footway", "steps"].includes(h)) surf = "unknown";
  else surf = "paved";   // roads, and cycleways, are paved unless tagged otherwise
  return way + "-" + surf;
}
const legCache = {};
async function brouterLeg(a, b, profile) {
  const key = [a.lat, a.lon, b.lat, b.lon, profile].map(v => typeof v === "number" ? v.toFixed(6) : v).join(",");
  if (legCache[key]) return legCache[key];
  const params = `lonlats=${a.lon.toFixed(6)},${a.lat.toFixed(6)}%7C${b.lon.toFixed(6)},${b.lat.toFixed(6)}`
    + `&profile=${profile}&alternativeidx=0&format=geojson`;
  // The router on this Mac first; brouter.de while it's being set up or fetching this area's map data.
  let text = await fetch("/api/brouter?" + params).then(r => r.text()).catch(() => "");
  if (text.startsWith("{") && !text.includes('"fallback"')) { planStatus(""); return legCache[key] = parseLeg(text); }
  try { planStatus(JSON.parse(text).status || ""); } catch { planStatus(""); }
  const url = "https://brouter.de/brouter?" + params;
  text = "";
  for (let attempt = 0; attempt < 4; attempt++) {   // the public server sometimes turns a request away when busy
    if (attempt) await new Promise(res => setTimeout(res, 700 * attempt));
    const res = await fetch(url).catch(() => null);
    text = res ? await res.text() : "";
    if (res?.ok && text.startsWith("{")) break;
  }
  if (!text.startsWith("{")) throw new Error(text.trim() || "the routing server didn't answer");
  return legCache[key] = parseLeg(text);
}
let planStatus = () => {};   // the Plan page shows what the local router is doing (setting up, downloading)
function parseLeg(text) {
  const f = JSON.parse(text).features[0], coords = f.geometry.coordinates;
  const pts = coords.map(c => [c[1], c[0]]), ele = coords.map(c => c[2] ?? null);
  // Each message row is a stretch of one way, ending at its point: give every step of the line the
  // surface of the stretch it's in.
  const [head, ...rows] = f.properties.messages, iLon = head.indexOf("Longitude"), iLat = head.indexOf("Latitude"), iTags = head.indexOf("WayTags");
  const surf = new Array(pts.length).fill("road-unknown");
  let i = 1;
  for (const row of rows) {
    const lon = +row[iLon] / 1e6, lat = +row[iLat] / 1e6, sf = surfaceOf(row[iTags] || "");
    let j = i;
    while (j < coords.length && !(Math.abs(coords[j][0] - lon) < 2e-6 && Math.abs(coords[j][1] - lat) < 2e-6)) j++;
    if (j >= coords.length) continue;
    for (; i <= j; i++) surf[i] = sf;
  }
  for (; i < pts.length; i++) surf[i] = surf[i - 1];
  return { pts, ele, surf, climb: +f.properties["filtered ascend"] || 0 };
}

function planPage() {
  const saved = JSON.parse(localStorage.getItem("plan") || "{}");
  const plan = { points: saved.points || [], profile: saved.profile || "trekking", name: saved.name || "", saved: saved.saved || "" };
  app.innerHTML = `
    <h1>Plan a ride</h1>
    <div class="sub">Click the map to add points; the route between them follows bike paths and quiet roads. Drag a point to move it, click it to remove it.</div>
    <div class="toolbar">
      <select id="pl-profile">${PLAN_PROFILES.map(([v, l]) => `<option value="${v}" ${v === plan.profile ? "selected" : ""}>${l}</option>`).join("")}</select>
      <button id="pl-undo">Undo last point</button> <button id="pl-back">Back to start</button> <button id="pl-clear">New route</button>
      <span class="muted" id="pl-router"></span>
      <span class="count" id="pl-stats"></span>
    </div>
    <div class="toolbar">
      <button id="pl-save">Save route…</button>
      <span id="pl-saving" hidden><input id="pl-name" placeholder="Route name" size="30"> <button id="pl-save-ok" class="primary">Save</button> <button id="pl-save-cancel">Cancel</button></span>
      <span class="muted" id="pl-msg"></span>
    </div>
    <div class="plan-wrap">
      <div id="map" class="map plan-map"></div>
      <div class="panel plan-routes">
        <h2>Saved routes</h2>
        <div id="pl-list"></div>
        <p class="muted small">Saved as GPX files in iCloud Drive › Rides › Routes, ready to import into Garmin Connect as a course.</p>
      </div>
    </div>
    <div class="panel plan-profile">
      <div class="readout" id="pl-readout">Add two points to see the route's elevation profile.</div>
      <div class="chart"><canvas id="pl-chart"></canvas></div>
      <div class="grade-key" id="pl-surfaces"></div>
    </div>`;
  map = L.map(document.getElementById("map"), { zoomSnap: 0.5, wheelPxPerZoomLevel: 40 });
  greyTiles().addTo(map);
  const hp = map.createPane("hover"); hp.style.zIndex = 650; hp.style.pointerEvents = "none";
  const home = homeArea();
  if (plan.points.length) map.fitBounds(L.latLngBounds(plan.points.map(p => [p.lat, p.lon])), { padding: [40, 40], maxZoom: 14 });
  else if (home) map.setView([home.lat, home.lon], 12);
  else map.setView([30, 0], 2);

  const lineLayer = L.layerGroup().addTo(map), pinLayer = L.layerGroup().addTo(map);
  let chart = null, dot = null, profilePts = [], run = 0, routed = null;
  const save = () => localStorage.setItem("plan", JSON.stringify(plan));   // the route you're working on, between visits
  const pin = (p, i) => {
    const last = i === plan.points.length - 1, cls = i === 0 ? "start" : last ? "end" : "via";
    const m = L.marker([p.lat, p.lon], { draggable: true, title: "Drag to move, click to remove",
      icon: L.divIcon({ className: "plan-pin " + cls, html: `<span>${i === 0 ? "S" : last ? "F" : i}</span>`, iconSize: [22, 22], iconAnchor: [11, 11] }) });
    // While dragging, re-route as fast as the router answers (one request at a time), so the line follows.
    let busy = false, again = false;
    const live = async () => {
      if (busy) { again = true; return; }
      busy = true;
      const ll = m.getLatLng(); plan.points[i] = { lat: ll.lat, lon: ll.lng };
      await update({ dragging: true });
      busy = false;
      if (again && dragging) { again = false; live(); }
    };
    let dragging = false;
    m.on("dragstart", () => { dragging = true; });
    m.on("drag", live);
    m.on("dragend", () => { dragging = false; const ll = m.getLatLng(); plan.points[i] = { lat: ll.lat, lon: ll.lng }; update(); });
    m.on("click", () => { plan.points.splice(i, 1); update(); });
    return m;
  };
  async function update(opts = {}) {
    save();
    const me = ++run;
    if (!opts.dragging) {   // (not while a point is being dragged: that would drop it)
      pinLayer.clearLayers();
      plan.points.forEach((p, i) => pin(p, i).addTo(pinLayer));
    }
    const stats = document.getElementById("pl-stats"), readout = document.getElementById("pl-readout");
    if (plan.points.length < 2) {
      routed = null;
      lineLayer.clearLayers(); if (chart) { chart.destroy(); chart = null; }
      stats.textContent = ""; document.getElementById("pl-surfaces").innerHTML = "";
      readout.textContent = plan.points.length ? "Click the map again to add the next point." : "Click the map to start your route.";
      return;
    }
    if (!opts.dragging) stats.textContent = "Routing…";
    let legs;
    try {
      legs = await Promise.all(plan.points.slice(1).map((b, i) => brouterLeg(plan.points[i], b, plan.profile)));
    } catch (e) {
      if (me === run) stats.textContent = "Couldn't route that: " + e.message;
      return;
    }
    if (me !== run) return;   // the plan changed while this was routing
    // One line for the whole route, with distance along it.
    const pts = [], ele = [], surf = [], dist = [];
    for (const l of legs) l.pts.forEach((p, k) => {
      if (k === 0 && pts.length) return;   // a leg starts where the last one ended
      dist.push(pts.length ? dist[dist.length - 1] + 1000 * km(...pts[pts.length - 1], ...p) : 0);
      pts.push(p); ele.push(l.ele[k]); surf.push(k === 0 ? l.surf[1] : l.surf[k]);
    });
    const total = dist[dist.length - 1], climb = legs.reduce((a, l) => a + l.climb, 0);
    routed = { pts, ele, total, climb };
    const bySurf = {};
    for (const w of Object.keys(WAYS)) for (const f of Object.keys(SURFS)) bySurf[w + "-" + f] = 0;
    for (let k = 1; k < pts.length; k++) bySurf[surf[k]] += dist[k] - dist[k - 1];
    lineLayer.clearLayers();
    // One polyline per run of the same surface (surf[k] is the step from point k-1 to point k).
    const runs = [];
    for (let k = 1; k < pts.length; k++) {
      if (runs.length && runs[runs.length - 1].kind === surf[k]) runs[runs.length - 1].to = k;
      else runs.push({ kind: surf[k], from: k - 1, to: k });
    }
    for (const r of runs) L.polyline(pts.slice(r.from, r.to + 1), { color: "#fff", weight: 8, interactive: false }).addTo(lineLayer);
    for (const r of runs) L.polyline(pts.slice(r.from, r.to + 1), { color: WAYS[wayOf(r.kind)][1](), weight: 4,
      dashArray: SURFS[surfOf(r.kind)][1], lineCap: surfOf(r.kind) === "unknown" ? "round" : "butt", interactive: false }).addTo(lineLayer);
    stats.innerHTML = `<b>${fmt.dist(total)} ${fmt.distU()}</b> · ${fmt.elev(climb)} ${fmt.elevU()} up`;
    document.getElementById("pl-surfaces").innerHTML = Object.entries(bySurf).filter(([, m]) => m > 0).map(([kd, m]) =>
      `<span>${lineSwatch(kd)} ${WAYS[wayOf(kd)][0]}, ${SURFS[surfOf(kd)][0]}: <b>${fmt.dist(m)} ${fmt.distU()}</b> (${Math.round(100 * m / total)}%)</span>`).join("");
    if (opts.dragging) return;   // the profile is redrawn once the point is let go
    // Elevation profile; hovering it shows the spot on the map.
    const { dk, ak } = profileUnits();
    const step = Math.max(1, Math.ceil(pts.length / 800));
    profilePts = pts.map((p, k) => ({ x: dist[k] * dk, y: (ele[k] ?? 0) * ak, ll: p, k })).filter((_, k) => k % step === 0 || k === pts.length - 1);
    if (chart) chart.destroy();
    chart = new Chart(document.getElementById("pl-chart"), {
      type: "line",
      data: { datasets: [{ data: profilePts, fill: "start", pointRadius: 0, borderWidth: 2, tension: 0.2,
        segment: { borderColor: x => WAYS[wayOf(surf[profilePts[x.p1DataIndex].k])][1](), backgroundColor: x => WAYS[wayOf(surf[profilePts[x.p1DataIndex].k])][1]() + "40" } }] },
      options: { animation: false, responsive: true, maintainAspectRatio: false, parsing: false,
        interaction: { mode: "nearest", axis: "x", intersect: false },
        plugins: { legend: { display: false }, tooltip: { enabled: false } },
        onHover: (_, els) => showAt(els[0]?.index),
        scales: { x: { type: "linear", min: 0, max: profilePts[profilePts.length - 1].x, ticks: { callback: v => v.toFixed(1) + " " + fmt.distU(), maxTicksLimit: 10 } },
                  y: { grace: "10%", ticks: { callback: v => Math.round(v).toLocaleString() + " " + fmt.elevU(), maxTicksLimit: 6 } } } },
    });
    charts.push(chart);
    readout.textContent = "Hover the profile to see that point on the map.";
  }
  function showAt(i) {
    const p = profilePts[i];
    if (!p) { if (dot) { dot.remove(); dot = null; } return; }
    if (!dot) dot = hoverDot(p.ll, css("--text")).addTo(map);
    dot.setLatLng(p.ll);
    const a = profilePts[Math.max(0, i - 3)], b = profilePts[Math.min(profilePts.length - 1, i + 3)];
    const g = b.x > a.x ? (b.y - a.y) / ((b.x - a.x) * (imperial ? 5280 : 1000)) * 100 : 0;
    document.getElementById("pl-readout").innerHTML = `${p.x.toFixed(1)} ${fmt.distU()} · ${Math.round(p.y).toLocaleString()} ${fmt.elevU()} · <b>${g.toFixed(1)}%</b>`;
  }
  document.getElementById("pl-chart").onmouseleave = () => showAt(null);
  map.on("click", e => { plan.points.push({ lat: e.latlng.lat, lon: e.latlng.lng }); update(); });
  document.getElementById("pl-profile").oninput = e => { plan.profile = e.target.value; update(); };
  document.getElementById("pl-undo").onclick = () => { plan.points.pop(); update(); };
  document.getElementById("pl-back").onclick = () => { if (plan.points.length > 1) { plan.points.push({ ...plan.points[0] }); update(); } };
  document.getElementById("pl-clear").onclick = () => {
    plan.points = []; plan.name = plan.saved = ""; closeSave(); update(); drawList();
  };

  // Saved routes: a .gpx per route in iCloud Drive › Rides › Routes, kept by the app's server.
  const msg = t => { document.getElementById("pl-msg").textContent = t; };
  planStatus = t => { const el = document.getElementById("pl-router"); if (el) el.textContent = t ? t + " Using brouter.de meanwhile." : ""; };
  const api = (path, body) => fetch(path, body ? { method: "POST", body: JSON.stringify(body) } : {}).then(r => r.json());
  // The saved routes, beside the map: click one to open it; Finder and delete buttons on each.
  const closeSave = () => { document.getElementById("pl-saving").hidden = true; document.getElementById("pl-save").hidden = false; };
  let routes = [], armed = null;
  let renaming = null;
  const drawList = () => {
    document.getElementById("pl-list").innerHTML = routes.length ? routes.map(r => {
      const info = `<span class="muted">${r.distance_m ? fmt.dist(r.distance_m) + " " + fmt.distU() + " · " : ""}${fmt.date(r.modified)}</span>`;
      const body = renaming === r.name
        ? `<div class="pr-name"><input class="pr-rename" value="${esc(r.name)}"></div>
           <div class="pr-acts"><button data-act="rename-ok" class="primary">Rename</button><button data-act="cancel">Cancel</button></div>`
        : armed === r.name
        ? `<div class="pr-name"><b>Delete "${esc(r.name)}"?</b><span class="muted">This removes its GPX file.</span></div>
           <div class="pr-acts"><button data-act="delete-ok" class="danger">Delete</button><button data-act="cancel">Cancel</button></div>`
        : `<div class="pr-name"><b>${esc(r.name)}</b>${info}</div>
           <div class="pr-acts hover"><button data-act="rename">Rename</button><button data-act="reveal" title="Show the .gpx file in Finder">Finder</button><button data-act="delete">Delete</button></div>`;
      return `<div class="plan-route${r.name === plan.saved ? " on" : ""}${renaming === r.name || armed === r.name ? " editing" : ""}" data-name="${esc(r.name)}">${body}</div>`;
    }).join("") : `<p class="muted">No saved routes yet. Press Save route… to keep one.</p>`;
    const inp = document.querySelector(".pr-rename");
    if (inp) {
      inp.focus(); inp.select();
      inp.onkeydown = e => { if (e.key === "Enter") doRename(); if (e.key === "Escape") { renaming = null; drawList(); } };
    }
  };
  const doRename = async () => {
    const old = renaming, name = document.querySelector(".pr-rename")?.value.trim();
    if (!name || name === old) { renaming = null; return drawList(); }
    const res = await api("/api/route/rename", { old, name }).catch(e => ({ error: e.message }));
    if (!res.ok) { msg(res.error || "Couldn't rename it."); return; }
    renaming = null;
    if (plan.saved === old) { plan.saved = plan.name = name; save(); }
    msg(""); refreshList();
  };
  const refreshList = async () => { routes = await api("/api/routes").catch(() => []); drawList(); };
  const openRoute = async name => {
    const res = await api("/api/route?name=" + encodeURIComponent(name));
    const m = /<(?:rides|ridelog):plan>([\s\S]*?)<\/(?:rides|ridelog):plan>/.exec(res.gpx || "");
    if (!m) { msg(res.error || "That file wasn't made here, so it can't be edited."); return; }
    const p = JSON.parse(new DOMParser().parseFromString(`<x>${m[1]}</x>`, "text/xml").documentElement.textContent);
    Object.assign(plan, { points: p.points, profile: p.profile || "trekking", name, saved: name });
    closeSave();
    document.getElementById("pl-profile").value = plan.profile;
    if (plan.points.length) map.fitBounds(L.latLngBounds(plan.points.map(q => [q.lat, q.lon])), { padding: [40, 40], maxZoom: 14 });
    msg(""); drawList(); update();
  };
  document.getElementById("pl-list").onclick = async e => {
    const row = e.target.closest(".plan-route");
    if (!row || e.target.closest("input")) return;
    const name = row.dataset.name, act = e.target.closest("button")?.dataset.act;
    if (act === "reveal") return api("/api/route/reveal", { name });
    if (act === "rename") { renaming = name; armed = null; return drawList(); }
    if (act === "rename-ok") return doRename();
    if (act === "delete") { armed = name; renaming = null; return drawList(); }
    if (act === "cancel") { armed = renaming = null; return drawList(); }
    if (act === "delete-ok") {
      armed = null;
      await api("/api/route/delete", { name });
      if (plan.saved === name) { plan.saved = ""; save(); }   // it stays on the map, unsaved
      msg(`Deleted "${name}".`);
      return refreshList();
    }
    if (row.classList.contains("editing")) return;
    openRoute(name);
  };
  const xmlEsc = t => String(t).replace(/[<>&"]/g, c => ({ "<": "&lt;", ">": "&gt;", "&": "&amp;", '"': "&quot;" }[c]));
  const gpx = name => `<?xml version="1.0" encoding="UTF-8"?>
<gpx version="1.1" creator="Rides" xmlns="http://www.topografix.com/GPX/1/1" xmlns:rides="https://github.com/icypools/rides">
<metadata><name>${xmlEsc(name)}</name><extensions><rides:distance>${routed.total.toFixed(0)}</rides:distance><rides:plan>${xmlEsc(JSON.stringify({ points: plan.points, profile: plan.profile }))}</rides:plan></extensions></metadata>
<trk><name>${xmlEsc(name)}</name><trkseg>
${routed.pts.map((p, k) => `<trkpt lat="${p[0].toFixed(6)}" lon="${p[1].toFixed(6)}">${routed.ele[k] != null ? `<ele>${(+routed.ele[k]).toFixed(1)}</ele>` : ""}</trkpt>`).join("\n")}
</trkseg></trk>
</gpx>
`;
  // Save route… opens a name box with a suggested name (the open route's own name, or one made
  // from the towns it passes); after saving, the box closes again.
  const town = p => api(`/api/town?lat=${p.lat}&lon=${p.lon}`).then(r => r.town?.replace(/^(Town|City|Village) of /, "")).catch(() => null);
  const suggestName = async () => {
    if (plan.saved) return plan.saved;
    const pts = routed.pts, a = { lat: pts[0][0], lon: pts[0][1] }, z = { lat: pts.at(-1)[0], lon: pts.at(-1)[1] };
    let name;
    if (km(a.lat, a.lon, z.lat, z.lon) < 0.5) {   // a loop: name it after the start and its farthest point
      const far = pts.reduce((best, p) => { const d = km(a.lat, a.lon, p[0], p[1]); return d > best.d ? { d, p } : best; }, { d: 0, p: pts[0] }).p;
      const [t0, t1] = await Promise.all([town(a), town({ lat: far[0], lon: far[1] })]);
      name = t0 ? (t1 && t1 !== t0 ? `${t0} loop via ${t1}` : `${t0} loop`) : "";
    } else {
      const [t0, t1] = await Promise.all([town(a), town(z)]);
      name = t0 && t1 ? (t0 === t1 ? `${t0} ride` : `${t0} to ${t1}`) : t0 || t1 || "";
    }
    name ||= "Route " + new Date().toLocaleDateString(undefined, { month: "short", day: "numeric" });
    name += ` (${fmt.dist(routed.total)} ${fmt.distU()})`;
    let n = name, i = 2;
    while (routes.some(r => r.name.toLowerCase() === n.toLowerCase())) n = `${name} ${i++}`;
    return n;
  };
  document.getElementById("pl-save").onclick = async () => {
    if (!routed) { msg("Add at least two points first."); return; }
    msg("");
    const inp = document.getElementById("pl-name");
    document.getElementById("pl-save").hidden = true; document.getElementById("pl-saving").hidden = false;
    inp.value = ""; inp.placeholder = "Suggesting a name…";
    const name = await suggestName();
    if (!inp.value) inp.value = name;
    inp.placeholder = "Route name"; inp.focus(); inp.select();
  };
  document.getElementById("pl-save-cancel").onclick = closeSave;
  document.getElementById("pl-name").onkeydown = e => { if (e.key === "Enter") document.getElementById("pl-save-ok").click(); if (e.key === "Escape") closeSave(); };
  document.getElementById("pl-save-ok").onclick = async () => {
    const name = document.getElementById("pl-name").value.trim();
    if (!name) { msg("Give the route a name."); document.getElementById("pl-name").focus(); return; }
    // Saving under the open route's name updates it; any other name makes a new route, never
    // replacing a different one.
    if (name !== plan.saved && routes.some(r => r.name.toLowerCase() === name.toLowerCase())) {
      msg(`There's already a route called "${name}". Pick another name.`); return;
    }
    const res = await api("/api/route/save", { name, gpx: gpx(name) }).catch(e => ({ error: e.message }));
    if (!res.ok) { msg("Couldn't save: " + (res.error || "unknown error")); return; }
    plan.name = plan.saved = name; save();
    closeSave();
    msg(`Saved "${name}".`);
    refreshList();
  };
  refreshList();
  update();
}

// Import: where rides come from (Garmin, Zwift, Peloton), with a button for each and what to do first.
const longDate = iso => new Date(iso + "T12:00").toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
const post = async (path, body) => (await fetch(path, { method: "POST", body: body instanceof Blob || typeof body === "string" ? body : JSON.stringify(body ?? {}) })).json();
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : word.endsWith("s") ? "es" : "s"}`;

function importResult(c = {}) {
  const parts = [];
  if (c.imported) parts.push(`added ${plural(c.imported, "ride")}`);
  if (c["new class"]) parts.push(`added ${plural(c["new class"], "new class")}`);
  if (c["streams added"]) parts.push(`second-by-second data for ${plural(c["streams added"], "class")}`);
  const already = (c.known || 0) + (c.duplicate || 0);
  if (already) parts.push(`${already} ${already === 1 ? "was" : "were"} already here`);
  if (c.skipped || c["skipped (not cycling)"]) parts.push(`${(c.skipped || 0) + (c["skipped (not cycling)"] || 0)} skipped (not rides)`);
  if (c.error) parts.push(`${c.error} couldn't be read`);
  const text = parts.join(", ") || "nothing new";
  return text[0].toUpperCase() + text.slice(1) + ".";
}

async function importPage(note) {
  const app = document.getElementById("app");
  app.innerHTML = `<h1>Import</h1><p class="muted">Loading…</p>`;
  let st;
  try { st = await post("api/import/status"); } catch { st = null; }
  if (!st || st.ok === false) {
    app.innerHTML = `<h1>Import</h1><p class="muted">Importing works in the Rides app.</p>`;
    return;
  }
  const n = src => st.rides[src] || 0;
  const g = st.garmin, pel = st.peloton;
  const soon = g.has_key && g.days_left <= 21;
  app.innerHTML = `
    <h1>Import</h1>
    <p class="muted">Rides come in by themselves each time the app opens (and with Cmd-R) from Garmin and Peloton once they're set up here. Rides already in Rides are never added twice.</p>
    <div class="imp-grid">
      <section class="panel imp">
        <h2>Garmin Connect <span class="pill ${g.has_key && !soon ? "ok" : "warn"}">${g.has_key ? (soon ? "Key expiring" : "Connected") : "Not set up"}</span></h2>
        <p class="muted">${plural(n("garmin"), "ride")} from Garmin.</p>
        ${g.has_key ? `
          <p>Your API key is good until <b>${longDate(g.expires)}</b>${g.days_left >= 0 ? ` (${plural(g.days_left, "day")})` : ""}.</p>
          <p><button id="g-check" class="primary">Check for new rides now</button> <button id="g-replace">Replace key…</button></p>` : `
          <p>Rides needs a Garmin Personal API key to bring in your rides.</p>`}
        <ol id="g-steps" class="imp-steps" ${g.has_key ? "hidden" : ""}>
          <li>Open <a href="${esc(g.key_page)}" target="_blank">Garmin's API key page</a> and sign in.</li>
          <li>Create a key (it can last up to a year) and copy it.</li>
          <li>Paste it here: <input id="g-key" type="password" placeholder="API key" size="24"> <button id="g-save" class="primary">Save key</button></li>
        </ol>
        <p id="g-msg" class="imp-msg"></p>
      </section>

      <section class="panel imp">
        <h2>Zwift <span class="pill ${g.has_key ? "ok" : "warn"}">${g.has_key ? "Through Garmin" : "Needs Garmin"}</span></h2>
        <p class="muted">${plural(n("zwift"), "ride")} from Zwift.</p>
        <p><b>Easiest:</b> link Zwift to Garmin Connect once (in Zwift: Settings › Connections › Garmin Connect). Every Zwift ride then comes in with your Garmin rides${g.has_key ? "" : ", once the Garmin key is set up"}.</p>
        ${st.zwift.folder ? `<p>Zwift also keeps every ride on this Mac, in Documents › Zwift › Activities.</p>
          <p><button id="z-folder" class="primary">Import from Zwift's folder</button> <button class="pick">Choose .fit files…</button></p>` : `
          <p>Or bring in .fit files you've downloaded from Zwift: <button class="pick">Choose .fit files…</button></p>`}
        <p id="z-msg" class="imp-msg"></p>
      </section>

      <section class="panel imp">
        <h2>Peloton <span class="pill ${pel.signed_in ? "ok" : "warn"}">${pel.signed_in ? "Signed in" : "Not signed in"}</span></h2>
        <p class="muted">${plural(n("peloton"), "class")} from Peloton.</p>
        ${pel.signed_in ? `
          <p>New classes come in, second by second, each time the app checks.</p>
          <p><button id="p-sync" class="primary">Get new classes now</button> <button id="p-out">Sign out</button></p>` : `
          <p>Sign in to bring in your classes with their second-by-second power, cadence and heart rate.</p>
          <form id="p-form" class="imp-form">
            <input id="p-email" type="email" placeholder="Peloton email" autocomplete="username">
            <input id="p-pass" type="password" placeholder="Password" autocomplete="current-password">
            <button class="primary">Sign in</button>
          </form>
          <p class="muted small">Your password is used once to sign in and isn't saved. Rides keeps only the token Peloton gives back, in your Mac's Keychain.</p>`}
        <h3>Older classes</h3>
        <ol class="imp-steps">
          <li>On onepeloton.com, open your profile › Workouts › Download Workouts.</li>
          <li><button id="p-csv">Choose the workouts CSV…</button>${pel.csv ? ` <span class="muted">Last imported ${longDate(pel.csv)}.</span>` : ""}</li>
        </ol>
        <p id="p-msg" class="imp-msg"></p>
      </section>

      <section class="panel imp">
        <h2>Other files</h2>
        <p>.fit files from any bike computer, or another ride site's export: .fit, .fit.gz, or a .zip of them.</p>
        <p><button class="pick primary">Choose files…</button></p>
        <p id="f-msg" class="imp-msg"></p>
      </section>
    </div>
    <input id="imp-files" type="file" multiple accept=".fit,.gz,.zip" hidden>
    <input id="imp-csv" type="file" accept=".csv" hidden>`;

  const $ = id => document.getElementById(id);
  const msg = (id, text, kind = "") => { const el = $(id); el.textContent = text; el.className = "imp-msg " + kind; };
  const busy = (btn, on) => { if (btn) btn.disabled = on; };
  // After an import, load the new rides and redraw the page (its counts), keeping the result line.
  const reload = async (id, text) => { db = await fetchDb(); if (location.hash.startsWith("#/import")) importPage({ id, text }); };

  // Garmin
  if ($("g-replace")) $("g-replace").onclick = () => { $("g-steps").hidden = false; $("g-key").focus(); };
  if ($("g-check")) $("g-check").onclick = () => checkGarmin();
  $("g-save").onclick = async () => {
    const key = $("g-key").value.trim();
    if (!key) return $("g-key").focus();
    msg("g-msg", "Checking the key with Garmin…");
    busy($("g-save"), true);
    const r = await post("api/key", { key });
    busy($("g-save"), false);
    if (!r.ok) return msg("g-msg", r.error, "error");
    const kn = document.getElementById("key-notice");
    delete kn.dataset.noKey;
    kn.hidden = true;
    say(`Garmin key saved. It's good until ${longDate(r.key_expires)}.`, "ok");
    setTimeout(() => say(""), 8000);
    await checkGarmin();
    importPage();
  };

  // Files (Zwift and anything else): send each one, then import them together.
  let fileMsg = "f-msg";
  document.querySelectorAll(".pick").forEach(b => b.onclick = () => {
    fileMsg = b.closest("section").querySelector(".imp-msg").id;
    $("imp-files").click();
  });
  $("imp-files").onchange = async e => {
    const files = [...e.target.files];
    e.target.value = "";
    if (!files.length) return;
    const batch = String(Date.now());
    try {
      let fit = 0;
      for (const [i, f] of files.entries()) {
        msg(fileMsg, `Reading ${i + 1} of ${files.length}…`);
        const r = await post(`api/import/file?batch=${batch}&name=${encodeURIComponent(f.name)}`, f);
        if (!r.ok) throw new Error(r.error);
        fit += r.fit;
      }
      if (!fit) return msg(fileMsg, "No .fit files in what you picked.", "error");
      msg(fileMsg, `Importing ${plural(fit, "ride file")}…`);
      const r = await post("api/import/run", { batch });
      if (!r.ok) throw new Error(r.error);
      msg(fileMsg, importResult(r.counts), "ok");
      if (r.counts.imported) await reload(fileMsg, importResult(r.counts));
    } catch (err) { msg(fileMsg, "Import failed: " + err.message, "error"); }
  };
  if ($("z-folder")) $("z-folder").onclick = async () => {
    msg("z-msg", "Importing from Zwift's folder…");
    busy($("z-folder"), true);
    const r = await post("api/import/zwift-folder");
    busy($("z-folder"), false);
    if (!r.ok) return msg("z-msg", r.error, "error");
    msg("z-msg", importResult(r.counts), "ok");
    if (r.counts.imported) await reload("z-msg", importResult(r.counts));
  };

  // Peloton
  if ($("p-form")) $("p-form").onsubmit = async e => {
    e.preventDefault();
    const email = $("p-email").value.trim(), password = $("p-pass").value;
    if (!email || !password) return;
    msg("p-msg", "Signing in to Peloton…");
    const r = await post("api/import/peloton-login", { email, password });
    $("p-pass").value = "";
    if (!r.ok) return msg("p-msg", r.error, "error");
    await importPage();
    $("p-sync").click();
  };
  if ($("p-out")) $("p-out").onclick = async () => { await post("api/import/peloton-logout"); importPage(); };
  if ($("p-sync")) $("p-sync").onclick = async () => {
    msg("p-msg", "Getting your Peloton classes… (the first time takes a few minutes)");
    busy($("p-sync"), true);
    const r = await post("api/import/peloton-sync");
    busy($("p-sync"), false);
    if (!r.ok) return msg("p-msg", r.error, "error");
    msg("p-msg", importResult(r.counts), "ok");
    if (r.counts["new class"] || r.counts["streams added"]) await reload("p-msg", importResult(r.counts));
  };
  $("p-csv").onclick = () => $("imp-csv").click();
  $("imp-csv").onchange = async e => {
    const f = e.target.files[0];
    e.target.value = "";
    if (!f) return;
    msg("p-msg", "Importing the workouts CSV…");
    const r = await post("api/import/peloton-csv", f);
    if (!r.ok) return msg("p-msg", "Import failed: " + r.error, "error");
    msg("p-msg", importResult(r.counts), "ok");
    if (r.counts.imported) await reload("p-msg", importResult(r.counts));
  };
  if (note && $(note.id)) msg(note.id, note.text, "ok");
}
