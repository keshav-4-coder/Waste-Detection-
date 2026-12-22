"use strict";
// Smart dustbin dashboard: reads /api/state and /api/events once or twice a second.

const $ = (id) => document.getElementById(id);
const NS = "http://www.w3.org/2000/svg";
let filter = "ALL";
let lastTotal = -1;
let lastLatest = "";
let isOnline = false;

// ---------- small helpers ----------
function esc(text) {
  const d = document.createElement("div");
  d.textContent = String(text);
  return d.innerHTML;
}
function pct(x) { return Math.round(x * 100) + "%"; }
function svg(tag, attrs) {
  const el = document.createElementNS(NS, tag);
  for (const k in attrs) el.setAttribute(k, attrs[k]);
  return el;
}
function ago(seconds) {
  if (seconds < 60) return Math.max(0, Math.round(seconds)) + " s";
  if (seconds < 3600) return Math.round(seconds / 60) + " min";
  return (seconds / 3600).toFixed(1) + " h";
}
async function getJSON(url) {
  const r = await fetch(url, { cache: "no-store" });
  if (!r.ok) throw new Error(url + " " + r.status);
  return r.json();
}

// ---------- theme ----------
(function theme() {
  try {
    const saved = localStorage.getItem("theme");
    if (saved) document.documentElement.dataset.theme = saved;
  } catch (e) { /* storage blocked: use the system theme */ }
  $("themeBtn").addEventListener("click", () => {
    const dark = document.documentElement.dataset.theme
      ? document.documentElement.dataset.theme === "dark"
      : matchMedia("(prefers-color-scheme: dark)").matches;
    const next = dark ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem("theme", next); } catch (e) { /* ignore */ }
  });
})();

// ---------- weather (optional, needs internet) ----------
const WEATHER = { 0: "Clear", 1: "Mostly clear", 2: "Partly cloudy", 3: "Cloudy", 45: "Fog", 48: "Fog", 51: "Light drizzle",
  53: "Drizzle", 55: "Heavy drizzle", 61: "Light rain", 63: "Rain", 65: "Heavy rain", 71: "Light snow", 73: "Snow",
  75: "Heavy snow", 80: "Rain showers", 81: "Rain showers", 82: "Heavy showers", 95: "Thunderstorm", 96: "Thunderstorm", 99: "Thunderstorm" };
async function loadWeather() {
  try {
    const url = "https://api.open-meteo.com/v1/forecast?latitude=27.7172&longitude=85.324" +
      "&current=temperature_2m,relative_humidity_2m,weather_code";
    const ctl = new AbortController();
    setTimeout(() => ctl.abort(), 5000);
    const r = await fetch(url, { signal: ctl.signal });
    const c = (await r.json()).current;
    const box = $("weather");
    box.textContent = "Kathmandu " + Math.round(c.temperature_2m) + "\u00b0C, " +
      (WEATHER[c.weather_code] || "Weather") + ", humidity " + c.relative_humidity_2m + "%";
    box.hidden = false;
  } catch (e) {
    $("weather").hidden = true;      // offline: simply hide the chip
  }
}

// ---------- charts ----------
function drawDonut(organic, inorganic) {
  const el = $("donut");
  el.replaceChildren();
  const total = organic + inorganic;
  const r = 44, c = 2 * Math.PI * r;
  el.appendChild(svg("circle", { cx: 60, cy: 60, r, fill: "none", stroke: "var(--line)", "stroke-width": 16 }));
  if (total) {
    const o = (organic / total) * c;
    el.appendChild(svg("circle", { cx: 60, cy: 60, r, fill: "none", stroke: "var(--inorganic)", "stroke-width": 16 }));
    el.appendChild(svg("circle", { cx: 60, cy: 60, r, fill: "none", stroke: "var(--organic)", "stroke-width": 16,
      "stroke-dasharray": o + " " + (c - o), transform: "rotate(-90 60 60)" }));
  }
  const t1 = svg("text", { x: 60, y: 62, "text-anchor": "middle", "font-size": 22, "font-weight": 700, fill: "var(--ink)" });
  t1.textContent = total ? Math.round((organic / total) * 100) + "%" : "-";
  const t2 = svg("text", { x: 60, y: 78, "text-anchor": "middle", "font-size": 9, fill: "var(--muted)" });
  t2.textContent = "organic";
  el.append(t1, t2);
  $("lgOrg").textContent = organic;
  $("lgIno").textContent = inorganic;
}

function drawTimeline(points) {
  const el = $("timeline");
  el.replaceChildren();
  [0, 0.5, 1].forEach((v) => {
    const y = 110 - v * 100;
    el.appendChild(svg("line", { x1: 0, x2: 360, y1: y, y2: y, stroke: "var(--line)", "stroke-width": 1, "vector-effect": "non-scaling-stroke" }));
  });
  if (!points.length) return;
  const slot = 360 / Math.max(points.length, 12);
  points.forEach((p, i) => {
    const h = Math.max(3, p.score * 100);
    el.appendChild(svg("rect", {
      x: i * slot + slot * 0.15, y: 110 - h, width: slot * 0.7, height: h, rx: 2,
      fill: p.kind === "ORGANIC" ? "var(--organic)" : "var(--inorganic)",
    }));
  });
}

function drawTopItems(items) {
  const box = $("topItems");
  if (!items.length) { box.innerHTML = '<div class="empty">No data yet</div>'; return; }
  const max = items[0][1];
  box.innerHTML = items.map(([name, n]) =>
    '<div class="bar-row"><span title="' + esc(name) + '">' + esc(name) + '</span><div class="bar-track"><i style="width:' +
    (n / max) * 100 + '%"></i></div><b>' + n + "</b></div>").join("");
}

// ---------- latest decision ----------
function ringSvg(score, kind) {
  const r = 26, c = 2 * Math.PI * r, v = score * c;
  const colour = kind === "ORGANIC" ? "var(--organic)" : "var(--inorganic)";
  return '<svg class="ring" viewBox="0 0 64 64"><circle cx="32" cy="32" r="26" fill="none" stroke="currentColor" opacity=".2" stroke-width="7"/>' +
    '<circle cx="32" cy="32" r="26" fill="none" stroke="' + colour + '" stroke-width="7" stroke-linecap="round" stroke-dasharray="' +
    v + " " + (c - v) + '" transform="rotate(-90 32 32)"/><text x="32" y="37" text-anchor="middle" font-size="15" font-weight="700" fill="currentColor">' +
    Math.round(score * 100) + "</text></svg>";
}

function renderLatest(e) {
  const key = e ? e.time + e.kind : "";
  if (key === lastLatest) return;
  lastLatest = key;
  const body = $("latestBody");
  if (!e) { body.innerHTML = '<div class="empty">No item sorted yet</div>'; $("latestTime").textContent = ""; return; }
  $("latestTime").textContent = e.time.replace("T", " ");
  const flags = [];
  if (e.hazard) flags.push('<span class="flag hazard">Hazardous item</span>');
  if (e.review) flags.push('<span class="flag review">Low confidence: please check</span>');
  if (!flags.length) flags.push('<span class="flag ok">No warnings</span>');
  const objs = (e.objects || []).map((o) => {
    const org = Math.round(o.organic * 100);
    const alts = (o.top || []).slice(1).map((t) => esc(t[0]) + " " + pct(t[1])).join(", ");
    return '<div class="obj"><div class="obj-top"><span>' + esc(o.label) + (o.hazard ? " (hazard)" : "") +
      "</span><span>" + org + "% organic</span></div>" +
      '<div class="split"><i class="o" style="width:' + org + '%"></i><i class="n" style="width:' + (100 - org) + '%"></i></div>' +
      (alts ? '<div class="alts">Also considered: ' + alts + "</div>" : "") + "</div>";
  }).join("");
  body.innerHTML =
    '<div class="verdict ' + e.kind + '">' + ringSvg(e.score, e.kind) +
    "<div><b>" + e.kind + "</b><small>" + (e.objects || []).length + " object(s) on the tray</small></div>" +
    '<div class="side">Thrown to<br><strong>' + (e.kind === "ORGANIC" ? "organic side" : "inorganic side") + "</strong></div></div>" +
    '<div class="flags">' + flags.join("") + "</div>" + '<div class="objs">' + objs + "</div>";
}

// ---------- health ----------
function healthItem(label, ok, text) {      // ok: true = green dot, false = red dot, null = grey dot
  const colour = ok === true ? "var(--organic)" : ok === false ? "var(--hazard)" : "var(--line)";
  return "<div><dt>" + label + '</dt><dd><span class="dot" style="background:' + colour + '"></span>' + esc(text) + "</dd></div>";
}
function levelBar(name, value, cls) {
  if (value === null || value === undefined || value < 0) {
    return '<div class="level ' + cls + '"><div class="level-top"><span>' + name + "</span><small>no sensor</small></div>" +
      '<div class="bar-track"><i style="width:0"></i></div></div>';
  }
  return '<div class="level ' + cls + '"><div class="level-top"><span>' + name + "</span><b>" + value + '% full</b></div>' +
    '<div class="bar-track"><i class="' + (value >= 80 ? "high" : "") + '" style="width:' + value + '%"></i></div></div>';
}

function renderState(data) {
  const st = data.state, s = data.stats;
  const online = data.online;

  const pill = $("sysPill");
  pill.className = "pill " + (online ? "on" : "off");
  pill.lastElementChild.textContent = online ? "System online" : "System offline";

  $("kTotal").textContent = s.total;
  $("kOrg").textContent = s.organic;
  $("kIno").textContent = s.inorganic;
  $("kConf").textContent = s.avg_conf === null ? "-" : pct(s.avg_conf);
  $("kWarn").textContent = s.hazard + s.review;
  drawDonut(s.organic, s.inorganic);
  drawTimeline(s.timeline);
  drawTopItems(s.top_items);

  const badge = $("liveBadge");
  badge.textContent = online ? "LIVE" : "OFFLINE";
  badge.className = "badge" + (online ? " live-on" : "");
  $("stText").textContent = online ? st.status : "Waiting for the system (start main.py)";
  $("stDot").className = "dot " + (!online ? "" : st.sorting ? "busy" : "ok");

  const rows = [
    healthItem("Camera", online ? !!st.camera : null, online ? (st.camera ? "Working" : "Not found") : "Unknown"),
    healthItem("Arduino", online ? !!st.arduino : null, online ? (st.arduino ? "Connected" : "Not connected") : "Unknown"),
    healthItem("Tray", online ? true : null, online ? (st.sorting ? "Moving to " + st.side.toLowerCase() : "Resting") : "Unknown"),
    healthItem("Objects in view", null, online ? String(st.objects_now) : "-"),
    healthItem("Model", null, online ? String(st.model).replace("openai/", "") : "-"),
    healthItem("Running for", null, online ? ago(data.server_time - st.started) : "-"),
  ];
  $("health").innerHTML = rows.join("");
  const lv = online ? st.levels : null;
  $("levels").innerHTML = levelBar("Organic bin", lv && lv.organic, "org") + levelBar("Inorganic bin", lv && lv.inorganic, "ino");

  if (online && st.event) renderLatest(st.event);
  return s.total;
}

// ---------- live picture ----------
let liveBusy = false;
function refreshLive(online) {
  const img = $("liveImg");
  if (!online) { img.hidden = true; $("liveEmpty").hidden = false; return; }
  if (liveBusy) return;
  liveBusy = true;
  const probe = new Image();
  probe.onload = () => { img.src = probe.src; img.hidden = false; $("liveEmpty").hidden = true; liveBusy = false; };
  probe.onerror = () => { liveBusy = false; };
  probe.src = "/live.jpg?t=" + Date.now();
}

// ---------- history ----------
async function loadHistory() {
  const events = await getJSON("/api/events?limit=40&kind=" + filter);
  const body = $("rows");
  if (!events.length) { body.innerHTML = '<tr><td colspan="6" class="empty">Nothing here yet</td></tr>'; return; }
  body.innerHTML = events.map((e) => {
    const items = (e.objects || []).map((o) => o.label).join(", ");
    const flags = (e.hazard ? '<span class="flag hazard">Hazard</span> ' : "") + (e.review ? '<span class="flag review">Review</span>' : "");
    const photo = e.image ? '<img class="thumb" loading="lazy" src="/captures/' + encodeURIComponent(e.image) + '" alt="Photo of the item" data-big="/captures/' + encodeURIComponent(e.image) + '">' : "-";
    return "<tr><td>" + esc(e.time.replace("T", " ")) + '</td><td><span class="tag ' + e.kind + '">' + e.kind + "</span></td>" +
      '<td class="items-cell">' + esc(items) + "</td><td>" + pct(e.score) + "</td><td>" + (flags || "-") + "</td><td>" + photo + "</td></tr>";
  }).join("");
}

$("tabs").addEventListener("click", (ev) => {
  const b = ev.target.closest("button");
  if (!b) return;
  filter = b.dataset.kind;
  document.querySelectorAll("#tabs button").forEach((x) => x.classList.toggle("on", x === b));
  loadHistory();
});
$("rows").addEventListener("click", (ev) => {
  const big = ev.target.dataset && ev.target.dataset.big;
  if (big) { $("photoBig").src = big; $("photoModal").hidden = false; }
});
$("photoClose").addEventListener("click", () => { $("photoModal").hidden = true; });
$("photoModal").addEventListener("click", (ev) => { if (ev.target.id === "photoModal") ev.target.hidden = true; });
document.addEventListener("keydown", (ev) => { if (ev.key === "Escape") $("photoModal").hidden = true; });

$("delBtn").addEventListener("click", async () => {
  if (!confirm("Delete all past data and photos? This cannot be undone.")) return;
  try {
    await fetch("/api/delete", { method: "POST" });
    lastTotal = -1; lastLatest = "";
    $("latestBody").innerHTML = '<div class="empty">No item sorted yet</div>';
    $("latestTime").textContent = "";
    tick(); loadHistory();
  } catch (e) { alert("Could not delete the data"); }
});

// ---------- main loop ----------
async function tick() {
  try {
    const data = await getJSON("/api/state");
    isOnline = data.online;
    const total = renderState(data);
    refreshLive(isOnline);
    if (total !== lastTotal) { lastTotal = total; loadHistory(); if (total === 0) renderLatest(null); }
    if (!data.online && data.stats.total) {
      const events = await getJSON("/api/events?limit=1&kind=ALL");   // show the last result while main.py is stopped
      if (events.length) renderLatest(events[0]);
    }
  } catch (e) {
    const pill = $("sysPill");
    pill.className = "pill off";
    pill.lastElementChild.textContent = "Dashboard server not reachable";
  }
}
tick();
setInterval(tick, 1000);
setInterval(() => { if (!document.hidden) refreshLive(isOnline); }, 500);
loadWeather();
setInterval(loadWeather, 10 * 60 * 1000);
