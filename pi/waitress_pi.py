#!/usr/bin/env python3
"""
WAITRESS ROBOT - Raspberry Pi brain  (pairs with the ESP32 actuator firmware v1.1)

Pi  : camera + ArUco, 6 ultrasonic sensors, keypad, ordering website, state machine
ESP : motors (L298N) + DFPlayer audio, driven by short text commands over UART

Run :  source ~/venv/bin/activate && python waitress_pi.py
Site:  http://<pi-ip>:5000
"""
import collections
import threading
import time

import cv2
import numpy as np
import serial
from flask import Flask, jsonify, render_template_string, request

# ======================= SETTINGS (tune these, write down every change) =======================
SERIAL_PORT = "/dev/serial0"
BAUD = 115200

# Camera / ArUco (recalibrate FOCAL_PX on the Pi camera)
RES = (640, 480)
MARKER_SIZE = 0.055            # real black-square width in metres
FOCAL_PX = 529
KITCHEN_ID = 0                 # table n uses marker n (1 to 5)
TABLES = range(1, 6)
REQUIRE_KITCHEN_MARKER = True  # at boot the robot must see marker 0, else it refuses to move

# Driving (ESP accepts -255..255)
CRUISE = 160
TURN = 150
STEER_GAIN = 90                # marker offset (-1..+1) x gain = wheel speed correction
MARKER_GRACE = 0.7             # keep going this long after the marker flickers out of view

# Distances
STOP_CM = 30                   # Pi stops the robot if the front is closer than this
CLEAR_CM = 60                  # a side needs at least this much free space to sidestep
STOP_DIST = 0.40               # stop this far (m) from the target marker

# Timing
OBSTACLE_WAIT = 3              # s waiting before trying to go around
OBSTACLE_GIVEUP = 15           # s then the trip is abandoned and the robot returns
SEARCH_STEP = 15               # degrees per search step
SPIN_MS_PER_DEG = 8            # CALIBRATE: how long a spin takes per degree at TURN speed
CREEP_MS = 800                 # about 30 cm, CALIBRATE
LOST_ATTEMPTS = 3
COLLECT_TIMEOUT = 60
HELP_REPEAT = 30
IDLE_PROMPT_S = 120            # replay "how can I help" after this much quiet, 0 = never

# Audio tracks on the SD card
TRK_GREETING = 1               # "Hello, welcome..."          (adjust to your files)
TRK_HOW_CAN_I_HELP = 2         # "How can I help you?"        (adjust to your files)
# Named lines the ESP already knows: table n, arrived, excuse, lost, returning, coming, lowbat

# Ultrasonic sensors: name -> (TRIG GPIO, ECHO GPIO)  (BCM numbers, echo through the divider)
SENSORS = {
    "front": (4, 17), "front_left": (27, 22), "front_right": (5, 6),
    "left": (13, 19), "right": (26, 12), "back": (16, 20),
}
SCAN_ORDER = ["front", "front_left", "front", "front_right", "front", "left", "right", "back"]

# Keypad (4x4)
ROW_PINS = [23, 24, 25, 8]
COL_PINS = [18, 21, 7, 9]
KEYS = [["1", "2", "3", "A"], ["4", "5", "6", "B"], ["7", "8", "9", "C"], ["*", "0", "#", "D"]]


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


# ======================= ESP32 LINK =======================
class ESP:
    def __init__(self):
        self.ser = serial.Serial(SERIAL_PORT, BAUD, timeout=0.1)
        self.lock = threading.Lock()
        self.alive = threading.Event()
        self.audio_done = threading.Event()
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        buf = b""
        while True:
            buf += self.ser.read(64)
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                line = raw.decode(errors="ignore").strip()
                if line:
                    self._handle(line)

    def _handle(self, line):
        if line.startswith("evt ready") or line == "ok pong":
            self.alive.set()
        elif line.startswith("evt audio_done"):
            self.audio_done.set()
        elif line.startswith("err"):
            log("ESP:", line)

    def send(self, cmd):
        with self.lock:
            self.ser.write((cmd + "\n").encode())

    def drive(self, left, right):
        left = max(-255, min(255, int(left)))
        right = max(-255, min(255, int(right)))
        self.send(f"m {left} {right}")     # ESP stops itself if this stops arriving (600 ms)

    def stop(self):
        self.send("s")

    def play(self, track, wait=False, timeout=10):
        self.audio_done.clear()
        self.send(f"t{track}")
        if wait:
            self.audio_done.wait(timeout)


# ======================= ULTRASONICS =======================
class Ultrasonics:
    def __init__(self):
        from gpiozero import DigitalInputDevice, DigitalOutputDevice
        self.dev = {n: (DigitalOutputDevice(t), DigitalInputDevice(e)) for n, (t, e) in SENSORS.items()}
        self.cm = {n: None for n in SENSORS}
        self.stamp = {n: 0.0 for n in SENSORS}
        self.ever = {n: False for n in SENSORS}
        threading.Thread(target=self._loop, daemon=True).start()

    @staticmethod
    def _read(trig, echo, timeout=0.012):      # 12 ms is about 2 m
        trig.on(); time.sleep(0.00001); trig.off()
        t0 = time.perf_counter()
        while not echo.value:
            if time.perf_counter() - t0 > timeout:
                return None
        start = time.perf_counter()
        while echo.value:
            if time.perf_counter() - start > timeout:
                return None
        return (time.perf_counter() - start) * 34300 / 2

    def _loop(self):
        while True:
            for name in SCAN_ORDER:            # one at a time so sensors don't hear each other
                trig, echo = self.dev[name]
                d = self._read(trig, echo)
                self.cm[name] = d
                self.stamp[name] = time.time()
                if d is not None:
                    self.ever[name] = True
                time.sleep(0.02)

    def get(self, name):
        """cm. 999 = nothing in range. 0 = stale reading, treated as blocked."""
        if time.time() - self.stamp[name] > 1.0:
            return 0
        d = self.cm[name]
        return 999 if d is None else d

    def front(self):
        return min(self.get(n) for n in ("front", "front_left", "front_right"))


# ======================= KEYPAD =======================
class Keypad:
    def __init__(self):
        from gpiozero import DigitalInputDevice, DigitalOutputDevice
        self.rows = [DigitalOutputDevice(p, initial_value=True) for p in ROW_PINS]
        self.cols = [DigitalInputDevice(p, pull_up=True) for p in COL_PINS]
        self.q = collections.deque()
        self.event = threading.Event()
        threading.Thread(target=self._loop, daemon=True).start()

    def _scan(self):
        for r, row in enumerate(self.rows):
            row.off()
            time.sleep(0.0005)
            for c, col in enumerate(self.cols):
                if col.is_active:
                    row.on()
                    return KEYS[r][c]
            row.on()
        return None

    def _loop(self):
        last = None
        while True:
            key = self._scan()
            if key and key != last:
                self.q.append(key)
                self.event.set()
            last = key
            time.sleep(0.05)

    def get(self):
        self.event.wait()
        key = self.q.popleft() if self.q else None
        if not self.q:
            self.event.clear()
        return key


# ======================= VISION (ArUco) =======================
if hasattr(cv2.aruco, "ArucoDetector"):
    _dict = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
    _det = cv2.aruco.ArucoDetector(_dict, cv2.aruco.DetectorParameters())
    detect = lambda img: _det.detectMarkers(img)[:2]
else:
    _dict = cv2.aruco.Dictionary_get(cv2.aruco.DICT_4X4_50)
    _params = cv2.aruco.DetectorParameters_create()
    detect = lambda img: cv2.aruco.detectMarkers(img, _dict, parameters=_params)[:2]


class Vision:
    def __init__(self):
        from picamera2 import Picamera2
        self.cam = Picamera2()
        self.cam.configure(self.cam.create_preview_configuration(main={"size": RES, "format": "RGB888"}))
        self.cam.start()
        self.lock = threading.Lock()
        self.markers = {}
        self.stamp = 0.0
        self.frames = 0
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            gray = cv2.cvtColor(self.cam.capture_array(), cv2.COLOR_BGR2GRAY)
            corners, ids = detect(gray)
            found = {}
            if ids is not None:
                half = gray.shape[1] / 2
                for c, i in zip(corners, ids.flatten()):
                    pts = c[0]
                    width = np.mean([np.linalg.norm(pts[k] - pts[(k + 1) % 4]) for k in range(4)])
                    found[int(i)] = {"offset": float((pts[:, 0].mean() - half) / half),
                                     "distance": float(MARKER_SIZE * FOCAL_PX / width)}
            with self.lock:
                self.markers, self.stamp = found, time.time()
                self.frames += 1
            time.sleep(0.03)                   # leave CPU for the sensor timing

    def latest(self, max_age=0.6):
        with self.lock:
            return dict(self.markers) if time.time() - self.stamp <= max_age else {}


# ======================= THE ROBOT (state machine) =======================
class Robot:
    def __init__(self):
        self.esp, self.us, self.vision, self.keys = ESP(), Ultrasonics(), Vision(), Keypad()
        self.lock = threading.Lock()
        self.queue = collections.deque()
        self.current = None
        self.state, self.msg, self.alert, self.notice = "BOOT", "Starting up", None, ""
        self.cancel, self.collected, self.reset_flag = threading.Event(), threading.Event(), threading.Event()
        self.cancellable = True
        self.boot_ok = False
        self.t0 = time.time()
        self.last_activity = time.time()
        self.last_help_say = 0.0
        self.last_seen = 0.0
        self.last_cmd = (0, 0)
        threading.Thread(target=self._key_loop, daemon=True).start()

    # ---------- helpers ----------
    def set_state(self, state, msg=""):
        self.state, self.msg = state, msg
        log(f"[{state}] {msg}")

    def go_help(self, reason):
        self.esp.stop()
        self.alert = reason
        self.current = None
        with self.lock:
            self.queue.clear()
        self.reset_flag.clear()
        self.last_help_say = 0.0
        self.set_state("HELP", reason)

    def aborted(self):
        return self.cancellable and self.cancel.is_set()

    # ---------- request intake (website and keypad both come here) ----------
    def submit(self, kind, table, source="web"):
        if kind not in ("deliver", "call"):
            return False, "Unknown request type"
        if table not in TABLES:
            return False, "Table must be 1 to 5"
        if self.state in ("BOOT", "HELP"):
            return False, "Robot is not ready"
        req = (kind, table)
        with self.lock:
            if req in self.queue or self.current == req:
                return False, "Already queued"
            self.queue.append(req)
        self.last_activity = time.time()
        log(f"Request from {source}: {kind} table {table}")
        return True, "Queued"

    def request_cancel(self):
        self.cancel.set()
        with self.lock:
            self.queue.clear()

    def _key_loop(self):
        call_until = 0.0
        while True:
            k = self.keys.get()
            if k is None:
                continue
            if k in "12345":
                kind = "call" if time.time() < call_until else "deliver"
                call_until = 0.0
                self.notice = self.submit(kind, int(k), "keypad")[1]
            elif k == "A":
                call_until = time.time() + 5        # A then a digit = call the robot to that table
            elif k == "#":
                self.collected.set()                # OK
            elif k == "*":
                self.request_cancel()
            elif k == "D":
                self.reset_flag.set()
            elif k == "B":
                self.esp.play(TRK_HOW_CAN_I_HELP)

    # ---------- boot ----------
    def boot(self):
        self.set_state("BOOT", "Checking the ESP32")
        for _ in range(5):
            self.esp.send("ping")
            if self.esp.alive.wait(2):
                break
        if not self.esp.alive.is_set():
            self.boot_ok = False
            return self.go_help("ESP32 is not answering. Check the serial wires.")

        self.set_state("BOOT", "Checking camera and sensors")
        time.sleep(3)
        if self.vision.frames == 0:
            self.boot_ok = False
            return self.go_help("Camera is not working.")
        if not self.us.ever["front"]:
            self.boot_ok = False
            return self.go_help("Front ultrasonic sensor gives no readings.")
        dead = [n for n, v in self.us.ever.items() if not v]
        if dead:
            self.notice = "No readings from: " + ", ".join(dead)
        if REQUIRE_KITCHEN_MARKER:
            end = time.time() + 5
            while time.time() < end and KITCHEN_ID not in self.vision.latest():
                time.sleep(0.2)
            if KITCHEN_ID not in self.vision.latest():
                self.boot_ok = False
                return self.go_help("Kitchen marker (ID 0) not visible. Park the robot at the kitchen.")

        self.boot_ok = True
        self.set_state("BOOT", "Greeting")
        self.esp.play(TRK_GREETING, wait=True)
        self.esp.play(TRK_HOW_CAN_I_HELP, wait=True)
        self.last_activity = time.time()
        self.set_state("IDLE", "Ready. Order on the website or the keypad.")

    # ---------- main loop ----------
    def run(self):
        self.boot()
        handlers = {"IDLE": self.do_idle, "NAVIGATING": self.do_navigating, "ARRIVED": self.do_arrived,
                    "RETURNING": self.do_returning, "HELP": self.do_help}
        while True:
            try:
                handlers[self.state]()
            except Exception as e:                 # never leave the wheels running on a bug
                log("ERROR", repr(e))
                self.go_help(f"Software error: {e}")
            time.sleep(0.05)

    def do_idle(self):
        self.cancel.clear()
        self.collected.clear()
        self.reset_flag.clear()
        with self.lock:
            if self.queue:
                self.current = self.queue.popleft()
        if self.current:
            self.set_state("NAVIGATING", "Starting a trip")
            return
        if IDLE_PROMPT_S and time.time() - self.last_activity > IDLE_PROMPT_S:
            self.esp.play(TRK_HOW_CAN_I_HELP)
            self.last_activity = time.time()
        time.sleep(0.1)

    def do_navigating(self):
        kind, table = self.current
        self.msg = f"Going to table {table}" if kind == "deliver" else f"Coming to table {table}"
        self.esp.send(f"table {table}" if kind == "deliver" else "coming")
        result = self.navigate_to(table)
        if result == "ok":
            self.set_state("ARRIVED", f"At table {table}")
        elif result == "cancelled":
            self.current = None
            self.set_state("RETURNING", "Cancelled, returning to the kitchen")
        elif result == "blocked":
            self.current = None
            self.set_state("RETURNING", "Path blocked too long, trip abandoned")
        else:
            self.go_help(f"Lost on the way to table {table}")

    def do_arrived(self):
        kind, table = self.current
        self.collected.clear()
        if kind == "deliver":
            self.esp.send("arrived")
            if not self.wait_collect(table):
                self.notice = f"Order for table {table} was not collected"
        else:
            time.sleep(3)
        self.current = None
        self.set_state("RETURNING", "Returning to the kitchen")

    def wait_collect(self, table):
        for attempt in range(2):
            if attempt:
                self.esp.send("arrived")
            self.msg = f"Waiting for OK at table {table}"
            end = time.time() + COLLECT_TIMEOUT
            while time.time() < end:
                if self.collected.is_set():
                    return True
                if self.cancel.is_set():
                    return False
                time.sleep(0.1)
        return False

    def do_returning(self):
        self.esp.send("returning")
        result = self.navigate_to(KITCHEN_ID, cancellable=False)
        if result == "ok":
            self.set_state("IDLE", "Back at the kitchen")
            self.last_activity = time.time()
        else:
            self.go_help("Could not get back to the kitchen")

    def do_help(self):
        if self.reset_flag.is_set():
            self.reset_flag.clear()
            self.alert = None
            if not self.boot_ok:
                self.boot()
            else:
                self.current = None
                self.set_state("IDLE", "Reset. Ready for orders.")
            return
        if self.esp.alive.is_set() and time.time() - self.last_help_say > HELP_REPEAT:
            self.last_help_say = time.time()
            self.esp.send("lost")
        time.sleep(0.2)

    # ---------- navigation ----------
    def navigate_to(self, target, cancellable=True):
        self.cancellable = cancellable
        lost_rounds, blocked_since, last_side = 0, None, 0.0
        self.last_seen = 0.0
        while True:
            if self.aborted():
                self.esp.stop()
                return "cancelled"

            # 1. obstacle check (ultrasonics)
            if self.us.front() < STOP_CM:
                self.esp.stop()
                now = time.time()
                if blocked_since is None:
                    blocked_since = now
                    self.esp.send("excuse")
                    self.msg = "Obstacle ahead, waiting for it to clear"
                waited = now - blocked_since
                if waited > OBSTACLE_GIVEUP:
                    return "blocked"
                if waited > OBSTACLE_WAIT and now - last_side > 3:
                    last_side = now
                    if self.sidestep():
                        blocked_since = None
                time.sleep(0.1)
                continue
            blocked_since = None

            # 2. find the target marker
            m = self.vision.latest().get(target)
            if m:
                lost_rounds = 0
                self.last_seen = time.time()
                if m["distance"] <= STOP_DIST:
                    self.esp.stop()
                    return "ok"
                corr = int(m["offset"] * STEER_GAIN)
                self.last_cmd = (CRUISE + corr, CRUISE - corr)
                self.esp.drive(*self.last_cmd)
            elif time.time() - self.last_seen < MARKER_GRACE:
                self.esp.drive(*self.last_cmd)      # marker flickered, keep going
            else:
                self.esp.stop()
                if self.search(target):
                    lost_rounds = 0
                else:
                    lost_rounds += 1
                    if lost_rounds >= LOST_ATTEMPTS:
                        self.esp.stop()
                        return "lost"
            time.sleep(0.1)

    def drive_for(self, left, right, seconds, watch_front=False):
        end = time.time() + seconds
        while time.time() < end:
            if self.aborted() or (watch_front and self.us.front() < STOP_CM):
                break
            self.esp.drive(left, right)
            time.sleep(0.1)
        self.esp.stop()

    def turn(self, degrees, direction):             # direction +1 = right, -1 = left
        self.drive_for(direction * TURN, -direction * TURN, degrees * SPIN_MS_PER_DEG / 1000)

    def search(self, target):
        self.msg = f"Searching for marker {target}"
        for _ in range(360 // SEARCH_STEP):
            if self.aborted():
                return False
            self.turn(SEARCH_STEP, +1)
            time.sleep(0.5)                         # let the camera settle on a fresh frame
            if target in self.vision.latest():
                self.last_seen = time.time()
                return True
        if self.us.front() > CLEAR_CM:              # nothing seen: creep and try again
            self.drive_for(CRUISE, CRUISE, CREEP_MS / 1000, watch_front=True)
        return False

    def sidestep(self):
        left, right = self.us.get("left"), self.us.get("right")
        if max(left, right) < CLEAR_CM:
            return False                            # both sides blocked, keep waiting
        d = -1 if left >= right else +1
        self.msg = "Going around the obstacle"
        self.turn(35, d)
        self.drive_for(CRUISE, CRUISE, CREEP_MS * 1.5 / 1000, watch_front=True)
        self.turn(35, -d)
        return True

    # ---------- status for the website ----------
    def status(self):
        return {
            "state": self.state, "msg": self.msg, "alert": self.alert, "notice": self.notice,
            "current": list(self.current) if self.current else None,
            "queue": [list(r) for r in self.queue],
            "sensors": {n: (None if v is None else round(v)) for n, v in self.us.cm.items()},
            "markers": sorted(self.vision.latest().keys()),
            "uptime": int(time.time() - self.t0),
        }


# ======================= WEBSITE =======================
app = Flask(__name__)
robot = None

PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Waitress Robot</title>
<style>
body{font-family:system-ui,sans-serif;max-width:480px;margin:0 auto;padding:16px;background:#f6f6f4;color:#222}
h1{font-size:1.3rem}.card{background:#fff;border-radius:12px;padding:14px;margin:12px 0;box-shadow:0 1px 3px #0002}
.grid{display:grid;grid-template-columns:repeat(5,1fr);gap:8px;margin-top:8px}
button{font-size:1rem;padding:12px;border:0;border-radius:10px;background:#1d6fd8;color:#fff}
button.alt{background:#2e8b57}button.red{background:#c0392b}button.grey{background:#666}
#alert{background:#fde8e6;color:#8a1f12;display:none}
</style></head><body>
<h1>Waitress Robot</h1>
<div class="card"><b id="state">Connecting...</b><div id="msg"></div><div id="notice"></div></div>
<div class="card" id="alert"></div>
<div class="card"><b>Bring my order to table</b><div class="grid" id="deliver"></div></div>
<div class="card"><b>Call the robot to table</b><div class="grid" id="call"></div></div>
<div class="card"><button class="alt" onclick="act('ok')">I collected my order</button>
<button class="red" onclick="act('cancel')">Cancel</button>
<button class="grey" onclick="act('reset')">Operator reset</button></div>
<div class="card" id="queue"></div>
<script>
function mk(id,kind,cls){const box=document.getElementById(id);
 for(let t=1;t<=5;t++){const b=document.createElement('button');b.textContent=t;if(cls)b.className=cls;
 b.onclick=()=>order(kind,t);box.appendChild(b);}}
async function post(url,body){const r=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body||{})});return r.json();}
async function order(kind,t){const j=await post('/api/order',{kind:kind,table:t});document.getElementById('notice').textContent=j.message;}
async function act(a){const j=await post('/api/'+a);document.getElementById('notice').textContent=j.message||'';}
async function poll(){try{const s=await (await fetch('/api/status')).json();
 document.getElementById('state').textContent=s.state;
 document.getElementById('msg').textContent=s.msg;
 if(s.notice)document.getElementById('notice').textContent=s.notice;
 const a=document.getElementById('alert');a.style.display=s.alert?'block':'none';a.textContent=s.alert||'';
 document.getElementById('queue').textContent='Queue: '+(s.queue.length?s.queue.map(r=>r[0]+' '+r[1]).join(', '):'empty');
 }catch(e){document.getElementById('state').textContent='Robot offline';}}
mk('deliver','deliver');mk('call','call','alt');poll();setInterval(poll,1000);
</script></body></html>"""


@app.get("/")
def index():
    return render_template_string(PAGE)


@app.get("/api/status")
def api_status():
    return jsonify(robot.status())


@app.post("/api/order")
def api_order():
    data = request.get_json(silent=True) or {}
    try:
        table = int(data.get("table"))
    except (TypeError, ValueError):
        return jsonify(ok=False, message="Table must be 1 to 5")
    ok, msg = robot.submit(data.get("kind"), table, "web")
    return jsonify(ok=ok, message=msg)


@app.post("/api/cancel")
def api_cancel():
    robot.request_cancel()
    return jsonify(ok=True, message="Cancelling")


@app.post("/api/ok")
def api_ok():
    robot.collected.set()
    return jsonify(ok=True, message="Thank you")


@app.post("/api/reset")
def api_reset():
    robot.reset_flag.set()
    return jsonify(ok=True, message="Reset requested")


if __name__ == "__main__":
    robot = Robot()
    threading.Thread(target=lambda: app.run(host="0.0.0.0", port=5000, threaded=True, use_reloader=False),
                     daemon=True).start()
    try:
        robot.run()
    except KeyboardInterrupt:
        pass
    finally:
        robot.esp.stop()
