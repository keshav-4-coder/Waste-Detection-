# Smart Dustbin: organic / inorganic waste segregation (IoT)

Webcam + CLIP model on the laptop decide organic or inorganic; an Arduino rotates and tilts a tray with two servos.
A local dashboard shows the live camera, results, health and history.

## Files
- `main.py`        edge program: detection, classification, Arduino link, logging
- `dustbin.ino`    Arduino firmware (upload with the Arduino IDE)
- `dashboard.py`   dashboard server; `frontend/` = its web page (index.html, style.css, app.js)

## Run
1. Upload `dustbin.ino`, then close the Serial Monitor.
2. Terminal 1: `sudo chmod a+rw /dev/ttyACM0` then `HF_HUB_OFFLINE=1 python3 main.py`
3. Terminal 2: `python3 dashboard.py`, then open http://localhost:8000

Keys in the video window: o / i = test throw, x = stop tray, b = relearn empty tray, q = quit.
`python3 main.py tower` tests only the servos.
