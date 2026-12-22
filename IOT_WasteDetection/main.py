"""Smart dustbin (v2): webcam -> CLIP model -> Arduino rotates (0 / 180 degrees), tilts, returns to 90.
Also writes live/state.json, live/live.jpg and events.jsonl for the dashboard (dashboard.py)."""
import csv
import json
import os
import sys
import time
from datetime import datetime

import cv2
import numpy as np
import serial
from PIL import Image
from serial.tools import list_ports

# ---------------- settings ----------------
CAMERA = "/dev/v4l/by-id/usb-Sonix_Technology_Co.__Ltd._Rapoo_Camera_SN0001-video-index0"
MODEL = "openai/clip-vit-base-patch32"   # more accurate but slower: "openai/clip-vit-base-patch16"
DETECT_SECONDS = 5      # capture this long after an object appears
MIN_DIFF = 18           # a pixel must differ this much from the empty tray (lower = more sensitive, finds thin items)
MIN_PIXELS = 40         # an object needs at least this many changed pixels (lower = smaller items)
MAX_OBJECTS = 4         # look at the biggest objects only
BG_FRAMES = 10          # pictures used to learn the empty tray
LOCK_WB = False         # False = the camera keeps natural colours itself; True = fix white balance (can tint the picture)
LOCK_EXPOSURE = False   # keep the exposure the camera chose for the empty tray, so a white item cannot darken the picture
EXPOSURE = None        # try 100-300 if bright items turn white (see the startup message); None = automatic
SORT_TIMEOUT = 30       # give up waiting for the Arduino after this many seconds
REVIEW_BELOW = 0.60     # a decision under this confidence is flagged "needs review" (the tray still sorts it)
LABEL_SECONDS = 8       # how long the labelled boxes stay on the live picture after a decision
LIVE_DIR = "live"       # live.jpg and state.json for the dashboard

# Every object is scored against ALL of these. Add the things you will show.
ORGANIC_ITEMS = [
    "a banana peel", "a fruit", "an apple", "an orange peel", "vegetable scraps", "a potato",
    "leftover food", "cooked rice", "a piece of bread", "an egg shell", "dry leaves", "a green leaf",
    "a flower", "tea leaves", "a bone", "a twig",
]
INORGANIC_ITEMS = [
    "a needle", "a pin", "a nail", "a screw", "a screwdriver", "a metal tool", "a key", "a coin",
    "a paper clip", "a spoon", "a metal can", "a metal wire", "a plastic bottle", "a plastic bottle cap",
    "a plastic wrapper", "a plastic bag", "a plastic toy", "a pen", "a glass bottle", "a piece of glass",
    "a battery", "an electronic part", "a piece of paper", "a cardboard piece", "a piece of cloth",
    "a rubber band", "a lighter", "a marker",
]
ORGANIC_SET, INORGANIC_SET = set(ORGANIC_ITEMS), set(INORGANIC_ITEMS)
# Items that must never be handled like ordinary waste. They are flagged on the dashboard.
HAZARD_ITEMS = {"a needle", "a pin", "a nail", "a screwdriver", "a metal tool", "a piece of glass",
                "a battery", "a lighter"}

KERNEL = np.ones((5, 5), np.uint8)
FONT = cv2.FONT_HERSHEY_SIMPLEX


# ---------------- Arduino ----------------
def open_arduino():
    port = next((p.device for p in list_ports.comports() if p.vid is not None), None)
    if port is None:
        print("No Arduino found (check the USB cable)")
        return None
    try:
        ser = serial.Serial(port, 9600, timeout=1)   # opening the port resets the Arduino
    except serial.SerialException as e:
        print("Cannot open", port, "-", e, "(close Serial Monitor and the Arduino IDE port)")
        return None
    end = time.time() + 8
    while time.time() < end:
        if "Ready" in ser.readline().decode(errors="ignore"):
            print("Arduino connected on", port)
            return ser
    print("Opened", port, "but the Arduino did not say Ready: upload dustbin.ino and try again")
    ser.close()
    return None


def wait_done(ser, timeout):
    end = time.time() + timeout
    while time.time() < end:
        if ser.readline().decode(errors="ignore").strip() == "DONE":
            return True
    return False


# python main.py tower  -> test only the tower, no camera or model
if len(sys.argv) > 1 and sys.argv[1] == "tower":
    ser = open_arduino()
    if ser is None:
        raise SystemExit(1)
    for cmd, name in ((b"O", "organic (0 degrees)"), (b"I", "inorganic (180 degrees)")):
        print("Testing", name)
        ser.write(cmd)
        print("  finished" if wait_done(ser, SORT_TIMEOUT) else "  no DONE reply: check servo power and wiring")
    raise SystemExit

# ---------------- model ----------------
from transformers import pipeline  # noqa: E402

print("Loading model (first run downloads it)...")
classifier = pipeline("zero-shot-image-classification", model=MODEL)


def short(label):
    return label.removeprefix("a ").removeprefix("an ")


def score_result(res):
    """res = [{'label', 'score'}, ...] -> (share of organic, best label, best score, top three)"""
    def top(names):   # best 3 per group, so a group with more labels has no advantage
        return sum(sorted((r["score"] for r in res if r["label"] in names), reverse=True)[:3])
    o, i = top(ORGANIC_SET), top(INORGANIC_SET)
    ranked = sorted(res, key=lambda r: r["score"], reverse=True)
    return o / (o + i), ranked[0]["label"], ranked[0]["score"], [(r["label"], r["score"]) for r in ranked[:3]]


def classify_images(images):
    out = classifier(images, candidate_labels=ORGANIC_ITEMS + INORGANIC_ITEMS)
    if out and isinstance(out[0], dict):
        out = [out]
    return [score_result(r) for r in out]


def square_crop(frame, x, y, w, h, scale, extra):
    H, W = frame.shape[:2]
    side = min(max(int(max(w, h) * scale + extra), 96), H, W)
    x0 = min(max(x + w // 2 - side // 2, 0), W - side)
    y0 = min(max(y + h // 2 - side // 2, 0), H - side)
    crop = cv2.resize(frame[y0:y0 + side, x0:x0 + side], (224, 224), interpolation=cv2.INTER_CUBIC)
    return Image.fromarray(cv2.cvtColor(crop, cv2.COLOR_BGR2RGB))


def analyse(frame, objs):
    """Score every object, then combine by area: the bigger share decides the side."""
    images = []
    for _, x, y, w, h in objs:
        images += [square_crop(frame, x, y, w, h, 1.1, 10), square_crop(frame, x, y, w, h, 1.8, 30)]
    scored = classify_images(images)
    details, total, organic = [], 0, 0.0
    for k, (n, x, y, w, h) in enumerate(objs):
        (p1, l1, s1, t1), (p2, l2, s2, t2) = scored[2 * k], scored[2 * k + 1]
        p = (p1 + p2) / 2
        label, top = (l1, t1) if s1 >= s2 else (l2, t2)
        details.append({"label": label, "p": p, "box": (x, y, w, h), "top": top, "hazard": label in HAZARD_ITEMS})
        total, organic = total + n, organic + n * p
    return organic / total, details


def draw(frame, details):
    img = frame.copy()
    for d in details:
        p, (x, y, w, h) = d["p"], d["box"]
        colour = (0, 0, 255) if d["hazard"] else ((80, 220, 80) if p > 0.5 else (255, 170, 60))
        cv2.rectangle(img, (x, y), (x + w, y + h), colour, 2)
        text = f"{short(d['label'])}: {'organic' if p > 0.5 else 'inorganic'} {max(p, 1 - p):.0%}"
        (tw, th), _ = cv2.getTextSize(text, FONT, 0.5, 1)
        tx = min(max(x, 0), max(img.shape[1] - tw - 6, 0))                  # keep the label inside the picture
        ty = y + th + 8 if y < 110 else y - 4                               # below the box if it is near the banner
        ty = min(max(ty, th + 4), img.shape[0] - 6)
        cv2.rectangle(img, (tx, ty - th - 4), (tx + tw + 6, ty + 4), (0, 0, 0), -1)
        cv2.putText(img, text, (tx + 3, ty), FONT, 0.5, colour, 1, cv2.LINE_AA)
    return img


if len(sys.argv) > 1:   # test a photo: python main.py photo.jpg
    res = classifier(Image.open(sys.argv[1]).convert("RGB"), candidate_labels=ORGANIC_ITEMS + INORGANIC_ITEMS)
    for r in res[:5]:
        print(f"{r['score']:.0%}  {r['label']}")
    p = score_result(res)[0]
    raise SystemExit(f"{'ORGANIC' if p > 0.5 else 'INORGANIC'} {max(p, 1 - p):.0%}")

arduino = open_arduino()
if arduino is None:
    print("Running with the camera only")

cam = cv2.VideoCapture(CAMERA, cv2.CAP_V4L2)
cam.set(cv2.CAP_PROP_BUFFERSIZE, 1)
if not cam.isOpened():
    raise SystemExit("Cannot open the webcam: check the CAMERA path")


# ---------------- helpers ----------------
def read_counts():   # from the log, so deleting data also resets these
    counts = {"ORGANIC": 0, "INORGANIC": 0}
    if os.path.exists("waste_log.csv"):
        with open("waste_log.csv", newline="") as f:
            for row in csv.reader(f):
                if len(row) == 4 and row[1] in counts:
                    counts[row[1]] += 1
    return counts


def moved(a, b):         # something is moving (hand, tray, ...)
    return (cv2.absdiff(a, b).max(axis=2) > 25).mean() > 0.01


def tray_mask(bg_mean):
    """Find the tray in the empty-tray picture (the bright area) so that edges, corners and the dark bin around
    it are ignored. Returns (mask of 0/1, mask at 1/4 size). Falls back to the whole picture if no clear tray."""
    gray = cv2.GaussianBlur(bg_mean.mean(axis=2).astype(np.uint8), (9, 9), 0)
    _, bright = cv2.threshold(gray, 0, 1, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    bright = cv2.morphologyEx(bright, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(bright, connectivity=8)
    mask = np.ones(gray.shape, np.uint8)
    if n > 1:
        big = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        area = stats[big, cv2.CC_STAT_AREA] / gray.size
        if 0.30 < area < 0.95:
            mask = cv2.erode((labels == big).astype(np.uint8), np.ones((25, 25), np.uint8))
            if mask.mean() < 0.1:
                mask = np.ones(gray.shape, np.uint8)
    return mask, mask[::4, ::4].astype(bool)


def find_objects(now_f, bg_mean, bg_thr, mask):
    """Everything that differs from the empty tray -> ([(pixels, x, y, w, h), ...], fraction changed)."""
    raw = ((np.abs(now_f - bg_mean).max(axis=2) > bg_thr) & (mask > 0)).astype(np.uint8)
    joined = cv2.dilate(raw, KERNEL, iterations=2)   # parts of one object become one blob
    n, labels, stats, _ = cv2.connectedComponentsWithStats(joined, connectivity=8)
    counts = np.bincount(labels.ravel(), weights=raw.ravel(), minlength=n)
    objs = [(int(counts[i]), *map(int, stats[i][:4])) for i in range(1, n) if counts[i] >= MIN_PIXELS]
    objs.sort(reverse=True)
    return objs[:MAX_OBJECTS], raw.sum() / max(int(mask.sum()), 1)


def build_lut(now_f, ref, mask4):
    """Learn, per colour channel, a curve that maps the camera's current colours back to the colours of the
    empty-tray picture. It cancels what auto white balance / auto exposure does to the whole picture.
    Only pixels that still look like empty tray are used, so objects do not disturb it."""
    y_all = now_f[::4, ::4][mask4].reshape(-1, 3) / 255
    grid = np.arange(256) / 255
    lut = np.empty((3, 256), np.float32)
    for c in range(3):
        y, x = y_all[:, c], ref[:, c] / 255
        bright = y > 0.1
        g = float(np.clip(np.median(x[bright] / y[bright]), 0.6, 1.6)) if bright.sum() > 500 else 1.0
        p = np.array([0.0, g, np.median(x - g * y)])
        for limit in (40 / 255, 25 / 255, 20 / 255):
            keep = np.abs(np.polyval(p, y) - x) < limit
            if keep.sum() < 500:
                break
            deg = 2 if np.ptp(np.percentile(y[keep], [5, 95])) > 0.15 else 1   # flat tray: straight line only
            p = np.polyfit(y[keep], x[keep], deg)
            p = np.concatenate([np.zeros(3 - len(p)), p])
        curve = np.polyval(p, grid)
        line = grid * g + np.median(x - g * y)
        if np.any(np.diff(curve) < 0) or np.abs(curve - line).max() > 0.2:                    # a curve that goes backwards is wrong: use a line
            curve = line
        lut[c] = np.clip(curve, 0, 1) * 255
    return lut


def apply_lut(img, lut):
    return np.stack([lut[c][img[:, :, c]] for c in range(3)], axis=2)


def stuck_item(old_bg, new_bg, mask, boxes):
    """After a throw: is something still lying on the tray? The tray returns a little rotated or shifted, so the
    old empty-tray picture is first lined up with the new one. Returns the lined-up old picture if an item is
    still there, otherwise None."""
    try:
        small = lambda a: cv2.resize(cv2.cvtColor(a.astype(np.uint8), cv2.COLOR_BGR2GRAY), None, fx=0.5, fy=0.5)
        g_old, g_new = small(old_bg), small(new_bg)
        keep = mask.copy()
        for x, y, w, h in boxes:                          # line up using the parts of the tray the item did not cover
            keep[max(y - 25, 0):y + h + 25, max(x - 25, 0):x + w + 25] = 0
        m = cv2.resize(keep, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_NEAREST)
        warp = np.eye(2, 3, dtype=np.float32)
        crit = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 60, 1e-4)
        cc, warp = cv2.findTransformECC(g_new, g_old, warp, cv2.MOTION_EUCLIDEAN, crit, m, 5)
        if cc < 0.8:
            return None
        warp[:, 2] *= 2                                   # back to full size
        h, w = old_bg.shape[:2]
        lined = cv2.warpAffine(old_bg, warp, (w, h), flags=cv2.INTER_LINEAR + cv2.WARP_INVERSE_MAP,
                               borderMode=cv2.BORDER_REPLICATE)
    except cv2.error:
        return None
    raw = (np.abs(new_bg - lined).max(axis=2) > 45) & (mask > 0)
    raw = cv2.morphologyEx(raw.astype(np.uint8), cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    return lined if raw.sum() > 0.02 * max(int(mask.sum()), 1) else None


def lock_camera():
    """Fix white balance (and optionally exposure) so the camera stops recolouring the picture."""
    if LOCK_WB:
        wb = cam.get(cv2.CAP_PROP_WB_TEMPERATURE) or 4500
        cam.set(cv2.CAP_PROP_AUTO_WB, 0)
        cam.set(cv2.CAP_PROP_WB_TEMPERATURE, wb)
    else:
        cam.set(cv2.CAP_PROP_AUTO_WB, 1)
    if EXPOSURE is not None or LOCK_EXPOSURE:
        value = EXPOSURE if EXPOSURE is not None else cam.get(cv2.CAP_PROP_EXPOSURE)
        cam.set(cv2.CAP_PROP_AUTO_EXPOSURE, 1)          # 1 = manual on Linux
        cam.set(cv2.CAP_PROP_EXPOSURE, value)
    print(f"Camera: white balance {'fixed at %.0f' % cam.get(cv2.CAP_PROP_WB_TEMPERATURE) if LOCK_WB else 'automatic (natural colours)'}, "
          f"exposure {cam.get(cv2.CAP_PROP_EXPOSURE):.0f}" + (" (fixed)" if EXPOSURE is not None or LOCK_EXPOSURE else " (automatic)"))


sorting, sort_started, side = False, 0.0, ""


def send(command):
    global arduino, sorting, sort_started, side
    try:
        arduino.reset_input_buffer()
        arduino.write(command)
        sorting, sort_started = True, time.time()
        side = "ORGANIC" if command == b"O" else "INORGANIC"
        print(f"Throwing at the {side.lower()} side")
    except (serial.SerialException, OSError) as e:
        print("Lost the Arduino:", e)
        arduino = None


def write_json(path, data):
    """Write a file in one step so the dashboard never reads half of it."""
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def write_live(img):
    ok_, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 70])
    if ok_:
        tmp = os.path.join(LIVE_DIR, "live.tmp")
        with open(tmp, "wb") as f:
            f.write(buf.tobytes())
        os.replace(tmp, os.path.join(LIVE_DIR, "live.jpg"))


def handle_arduino_line(line):
    """Returns True when the Arduino says DONE."""
    global levels
    if line == "DONE":
        return True
    if line.startswith("LEVEL"):
        try:
            _, o, i = line.split()
            levels = {"organic": int(o), "inorganic": int(i)}
        except ValueError:
            pass
    elif line == "STOPPED":
        print("Arduino: tray stopped and returned to rest")
    return False


retry_at = 0.0
levels = None            # bin fill levels from the optional Arduino sensors
START = time.time()
os.makedirs(LIVE_DIR, exist_ok=True)

# ---------------- main loop ----------------
for _ in range(30):  # let exposure settle
    ok, frame = cam.read()
if not ok:
    raise SystemExit("Camera not working: change CAMERA")
lock_camera()
for _ in range(15):      # settle again with the fixed settings
    ok, frame = cam.read()

prev = cv2.GaussianBlur(frame, (5, 5), 0)
bg_mean = bg_thr = bg_ref = None
mask, mask4 = None, None
after_throw, thrown_boxes, mask_area = False, [], 1.0
lut, lut_at = None, 0.0           # colour correction, refreshed twice a second
collecting = []                   # pictures of the empty tray being collected
need_bg = True                    # learn the empty tray first (and after every throw, because the tray never returns to exactly the same spot)
present_since = None              # when the current object appeared
moved_at = time.time()
last_shot, same, stopped = None, 0, False
last = "Waste: none"
last_details, last_event, labels_until, live_details = [], None, 0.0, []
live_at = state_at = level_at = 0.0
print("Learning the empty tray: keep it clear")

while True:
    ok, frame = cam.read()
    if not ok:
        print("Camera stopped sending pictures")
        break
    now = cv2.GaussianBlur(frame, (5, 5), 0)
    now_f = now.astype(np.float32)
    t = time.time()
    if moved(prev, now):
        moved_at = t
    prev = now
    calm = t - moved_at >= 0.5
    objs = []

    if arduino:                       # read everything the Arduino says (DONE, LEVEL, STOPPED)
        try:
            while arduino.in_waiting:
                if handle_arduino_line(arduino.readline().decode(errors="ignore").strip()) and sorting:
                    sorting, need_bg, collecting, after_throw = False, True, [], True   # tray moved: learn the empty tray again
                    moved_at = time.time() + 1.0                    # let the tray settle first
        except (serial.SerialException, OSError) as e:
            print("Lost the Arduino:", e)
            arduino, sorting = None, False
        if arduino and not sorting and t - level_at > 30:   # ask for the bin levels now and then
            try:
                arduino.write(b"L")
            except (serial.SerialException, OSError):
                pass
            level_at = t
    if arduino is None and not sorting and t - retry_at > 5:   # USB dropped: try to reconnect
        retry_at = t
        print("Trying to reconnect the Arduino...")
        arduino = open_arduino()
        moved_at = time.time()
    if sorting and t - sort_started > SORT_TIMEOUT:
        print("Arduino did not finish in time: check servo power")
        sorting, need_bg, collecting, moved_at, after_throw = False, True, [], time.time(), True

    if sorting:
        status = f"Throwing at {side} side..."
    elif need_bg:                     # learn what the empty tray looks like
        status = "Learning empty tray..."
        if calm:
            collecting.append(now_f)
        else:
            collecting = []
        if len(collecting) >= BG_FRAMES:
            stack = np.stack(collecting)
            new_mean = stack.mean(axis=0)
            lined = stuck_item(bg_mean, new_mean, mask, thrown_boxes) if (after_throw and bg_mean is not None and mask is not None) else None
            if lined is not None:     # the item did not fall: keep the old empty tray so it is seen again
                print("The item is still on the tray: it will be thrown again")
                bg_mean = lined.astype(np.float32)
            else:
                bg_mean = new_mean
                if mask is not None:  # the tray rests a little differently each time: follow it, if the result is sane
                    m2, m24 = tray_mask(new_mean)
                    if abs(float(m2.mean()) - mask_area) < 0.12:
                        mask, mask4 = m2, m24
            after_throw = False
            bg_thr = np.maximum(MIN_DIFF, 4 * stack.std(axis=0).max(axis=2))   # noisy pixels get a higher limit
            if mask is None:          # find the tray (press b to find it again)
                mask, mask4 = tray_mask(bg_mean)
                mask_area = float(mask.mean())
            bg_ref = bg_mean[::4, ::4][mask4].reshape(-1, 3)   # empty-tray pixels used to measure camera shifts
            print(f"Tray area: {mask.mean():.0%} of the picture (blue outline; only this area is watched)")
            lut = None
            need_bg, collecting = False, []
            present_since, last_shot, same, stopped = None, None, 0, False
            print("Ready for the next item")
    else:
        if lut is None or t - lut_at > 0.5:
            lut, lut_at = build_lut(now_f, bg_ref, mask4), t
        fixed = apply_lut(now, lut)
        objs, changed = find_objects(fixed, bg_mean, bg_thr, mask)
        if changed > 0.5:             # light changed or the camera moved, not an object
            need_bg, collecting, status = True, [], "Light changed, relearning..."
        elif not objs:                # empty tray: nothing to do
            present_since, last_shot, same, stopped = None, None, 0, False
            status = "Waiting for object"
            if calm:                  # follow slow light changes
                cv2.accumulateWeighted(fixed, bg_mean, 0.01)
        else:
            if present_since is None:
                present_since = t
            if last_shot is not None and moved(last_shot, now):
                # a different object: restart, quickly if we had stopped
                present_since = t - (DETECT_SECONDS - 1) if stopped else t
                last_shot, same, stopped = None, 0, False

            left = DETECT_SECONDS - (t - present_since)
            status = "Stopped: same picture 3 times" if stopped else f"{len(objs)} object(s), capture in {max(left, 0):.0f}s"

            if not stopped and left <= 0 and calm:
                frame_c = frame.copy()   # the camera's own natural colours (the correction is only for finding objects)
                organic_share, details = analyse(frame_c, objs)
                organic = organic_share > 0.5
                kind = "ORGANIC" if organic else "INORGANIC"
                score = organic_share if organic else 1 - organic_share
                for d in details:
                    print(f"  {short(d['label'])}: organic {d['p']:.0%} / inorganic {1 - d['p']:.0%}")
                hazard = any(d["hazard"] for d in details)
                review = score < REVIEW_BELOW
                if hazard:
                    print("  WARNING: sharp or hazardous item detected")
                if review:
                    print("  Low confidence: flagged for review")
                last = f"Waste: {kind} {score:.0%}"
                os.makedirs("captures", exist_ok=True)
                stamp = datetime.now()   # same time in the file name and the log
                image_name = f"{stamp:%Y%m%d_%H%M%S}_{kind}.jpg"
                cv2.imwrite(f"captures/{image_name}", draw(frame_c, details))
                print(last)
                with open("waste_log.csv", "a", newline="") as f:
                    csv.writer(f).writerow([stamp.isoformat(timespec="seconds"), kind,
                                            " + ".join(short(d["label"]) for d in details), round(score, 3)])
                last_details = [{"label": short(d["label"]), "organic": round(d["p"], 3), "hazard": d["hazard"],
                                 "top": [[short(l), round(v, 3)] for l, v in d["top"]]} for d in details]
                last_event = {"time": stamp.isoformat(timespec="seconds"), "kind": kind, "score": round(score, 3),
                              "objects": last_details, "hazard": hazard, "review": review, "image": image_name}
                with open("events.jsonl", "a") as f:
                    f.write(json.dumps(last_event) + "\n")
                labels_until = time.time() + LABEL_SECONDS
                live_details = details
                thrown_boxes = [d["box"] for d in details]
                if arduino:
                    send(b"O" if organic else b"I")
                last_shot, same = now, same + 1
                present_since = time.time()
                if same >= 3:
                    stopped = True
                    print("Same picture 3 times, stopped until something changes")

    view = frame.copy()
    if mask is not None and not need_bg:   # show the watched area
        cs, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        cv2.drawContours(view, cs, -1, (255, 120, 0), 1)
    for _, x, y, w, h in objs:        # show what the camera sees as waste
        cv2.rectangle(view, (x, y), (x + w, y + h), (0, 255, 255), 1)
    if t < labels_until:              # labelled boxes after a decision
        view = draw(view, live_details)
    if t - live_at > 0.4:
        write_live(view)
        live_at = t
    counts = read_counts()
    if t - state_at > 0.5:
        write_json(os.path.join(LIVE_DIR, "state.json"), {
            "updated": time.time(), "started": START, "status": status, "last": last, "sorting": sorting,
            "side": side, "arduino": arduino is not None, "camera": True, "objects_now": len(objs),
            "levels": levels, "model": MODEL, "counts": counts, "event": last_event})
        state_at = t
    lines = [last, status, f"Organic: {counts['ORGANIC']}   Inorganic: {counts['INORGANIC']}"]
    overlay = view.copy()                                   # dark banner so the text is always readable
    cv2.rectangle(overlay, (0, 0), (view.shape[1], 14 + 26 * len(lines)), (0, 0, 0), -1)
    view = cv2.addWeighted(overlay, 0.55, view, 0.45, 0)
    for i, text in enumerate(lines):
        cv2.putText(view, text, (10, 28 + 26 * i), FONT, 0.65, (0, 255, 0), 2, cv2.LINE_AA)
    cv2.imshow("Smart dustbin  (o / i = test, x = stop tray, b = reset, q = quit)", view)
    key = cv2.waitKey(1) & 0xFF
    if key == ord("q"):
        break
    if key == ord("b"):               # press with NOTHING in view
        need_bg, collecting, sorting, last, mask = True, [], False, "Waste: none", None
    if key == ord("x") and arduino:   # emergency stop: the tray returns to rest
        try:
            arduino.write(b"X")
        except (serial.SerialException, OSError):
            pass
    if key in (ord("o"), ord("i")) and arduino and not sorting:   # manual test of the tower
        send(b"O" if key == ord("o") else b"I")

cam.release()
cv2.destroyAllWindows()
if arduino:
    arduino.close()