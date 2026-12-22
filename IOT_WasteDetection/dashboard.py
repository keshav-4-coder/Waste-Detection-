"""Smart dustbin dashboard server (v2).

Run:  python3 dashboard.py     then open http://localhost:8000
It reads the files written by main.py and serves the web page in the frontend/ folder:
    live/state.json   live status of the system          live/live.jpg   latest camera picture
    events.jsonl      one JSON record per decision       captures/       annotated photo of each decision
    waste_log.csv     simple log (used if events.jsonl is missing)
"""
import csv
import glob
import json
import os
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
FRONTEND = os.path.join(HERE, "frontend")
STATIC = {"/": "index.html", "/index.html": "index.html", "/style.css": "style.css", "/app.js": "app.js"}
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".js": "application/javascript; charset=utf-8", ".jpg": "image/jpeg"}
ONLINE_WITHIN = 6        # seconds: main.py counts as running if it updated state.json this recently


def data_path(*parts):
    return os.path.join(HERE, *parts)


# ---------------- data ----------------
def read_events():
    """All decisions, oldest first."""
    events = []
    path = data_path("events.jsonl")
    if os.path.exists(path):
        with open(path) as f:
            for line in f:
                try:
                    events.append(json.loads(line))
                except ValueError:
                    pass                 # a half-written last line
        return events
    log = data_path("waste_log.csv")     # fall back to the plain log
    if os.path.exists(log):
        with open(log, newline="") as f:
            for row in csv.reader(f):
                if len(row) == 4:
                    t, kind, items, score = row
                    name = f"{t.replace('-', '').replace('T', '_').replace(':', '')}_{kind}.jpg"
                    events.append({"time": t, "kind": kind, "score": float(score), "hazard": False, "review": False,
                                   "objects": [{"label": i, "organic": 1.0 if kind == "ORGANIC" else 0.0,
                                                "hazard": False, "top": []} for i in items.split(" + ")],
                                   "image": name})
    return events


def read_state():
    try:
        with open(data_path("live", "state.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def statistics(events):
    total = len(events)
    organic = sum(e["kind"] == "ORGANIC" for e in events)
    items = Counter(o["label"] for e in events for o in e.get("objects", []))
    return {
        "total": total, "organic": organic, "inorganic": total - organic,
        "hazard": sum(bool(e.get("hazard")) for e in events),
        "review": sum(bool(e.get("review")) for e in events),
        "avg_conf": round(sum(e["score"] for e in events) / total, 3) if total else None,
        "top_items": items.most_common(8),
        "timeline": [{"time": e["time"], "kind": e["kind"], "score": e["score"]} for e in events[-30:]],
    }


def api_state():
    state = read_state()
    online = bool(state) and time.time() - state.get("updated", 0) < ONLINE_WITHIN
    return {"online": online, "state": state, "stats": statistics(read_events()), "server_time": time.time()}


def api_events(kind, limit):
    events = read_events()
    if kind in ("ORGANIC", "INORGANIC"):
        events = [e for e in events if e["kind"] == kind]
    return list(reversed(events[-limit:]))


def csv_export():
    lines = ["time,type,confidence,items,hazard,needs_review"]
    for e in read_events():
        items = " + ".join(o["label"] for o in e.get("objects", []))
        lines.append(f'{e["time"]},{e["kind"]},{e["score"]},"{items}",{bool(e.get("hazard"))},{bool(e.get("review"))}')
    return "\n".join(lines) + "\n"


def delete_data():
    for path in (glob.glob(data_path("captures", "*.jpg")) + [data_path("waste_log.csv"), data_path("events.jsonl")]):
        try:
            os.remove(path)
        except OSError:
            pass


# ---------------- server ----------------
class Handler(BaseHTTPRequestHandler):
    def reply(self, body, kind, status=200, extra=None):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, path, kind):
        try:
            with open(path, "rb") as f:
                self.reply(f.read(), kind)
        except OSError:
            self.reply("Not found", "text/plain", 404)

    def do_GET(self):
        url = urlparse(self.path)
        path, query = url.path, parse_qs(url.query)
        if path in STATIC:
            name = STATIC[path]
            self.send_file(os.path.join(FRONTEND, name), TYPES[os.path.splitext(name)[1]])
        elif path == "/api/state":
            self.reply(json.dumps(api_state()), "application/json")
        elif path == "/api/events":
            kind = query.get("kind", ["ALL"])[0]
            try:
                limit = max(1, min(int(query.get("limit", ["40"])[0]), 500))
            except ValueError:
                limit = 40
            self.reply(json.dumps(api_events(kind, limit)), "application/json")
        elif path == "/api/export.csv":
            self.reply(csv_export(), "text/csv", extra={"Content-Disposition": "attachment; filename=waste_log.csv"})
        elif path == "/live.jpg":
            self.send_file(data_path("live", "live.jpg"), "image/jpeg")
        elif path == "/latest.jpg":
            photos = glob.glob(data_path("captures", "*.jpg"))
            if photos:
                self.send_file(max(photos, key=os.path.getmtime), "image/jpeg")
            else:
                self.reply("No capture", "text/plain", 404)
        elif path.startswith("/captures/"):
            name = os.path.basename(path)             # no folders: blocks ../ tricks
            self.send_file(data_path("captures", name), "image/jpeg")
        else:
            self.reply("Not found", "text/plain", 404)

    def do_POST(self):
        # the delete button on the page sends an Origin header; other web pages are refused
        origin = self.headers.get("Origin")
        if self.path != "/api/delete" or origin not in ("http://localhost:8000", "http://127.0.0.1:8000"):
            self.reply("Forbidden", "text/plain", 403)
            return
        delete_data()
        self.reply(json.dumps({"ok": True}), "application/json")

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    print("Dashboard: http://localhost:8000   (keep main.py running in another terminal)")
    ThreadingHTTPServer(("127.0.0.1", 8000), Handler).serve_forever()
