#!/usr/bin/env python3
"""
WAITRESS ROBOT - Raspberry Pi brain  (pairs with the ESP32 actuator firmware v1.1)

Pi  : camera + ArUco, 6 ultrasonic sensors, keypad, ordering website, state machine
ESP : motors (L298N) + DFPlayer audio, driven by short text commands over UART

Run :  python3 waitress_pi.py
Site:  http://<pi-ip>:5000
       - live camera view (raw stream at /video)
       - TEST MODE switch: motors off, orders disabled, camera + sensors stay live
       - SYSTEM CHECKS panel at the bottom: every check runs, nothing stops at the first failure

Optional: python3 waitress_pi.py --camera   (camera only, no ESP32 / sensors / keypad)
If the robot hardware fails to start, the script falls back to camera-only automatically.
"""
import collections
import hmac
import sys
import threading
import time
import traceback

import cv2
import numpy as np
from flask import Flask, Response, jsonify, request

# ======================= SETTINGS (tune these, write down every change) =======================
VERSION = "v8 2026-11-30 (USB or wire link to ESP32)"
WEB_PORT = 5000

# How the Pi reaches the ESP32 (firmware v1.4 or newer talks on both at once):
#   "auto"          = the USB cable if the ESP32 is plugged into the Pi (/dev/ttyUSB* or /dev/ttyACM*), else the wires
#   "/dev/serial0"  = always the TX/RX wires (Pi pins 8 and 10)
#   "/dev/ttyUSB0"  = always the USB cable
SERIAL_PORT = "auto"
BAUD = 115200
# Every line to/from the ESP32 ends in "*HH" (CRC-8, poly 0x07). Needs ESP32 firmware v1.2 or newer.
# True  = send checksums, and ignore any ESP32 line without a valid one (line noise can't fake a command)
# False = old v1.1 firmware (plain text, no checksum)
LINK_CRC = True

# Camera / ArUco (recalibrate FOCAL_PX on the Pi camera)
RES = (640, 480)
MARKER_SIZE = 0.055            # real black-square width in metres
FOCAL_PX = 529
KITCHEN_ID = 0                 # table n uses marker n (1 to 10)
TABLES = range(1, 11)
REQUIRE_KITCHEN_MARKER = True  # at boot the robot must see marker 0, else it refuses to move
NAMES = {KITCHEN_ID: "Kitchen", **{t: f"Table {t}" for t in TABLES}}   # labels in the camera view

# Camera view on the website
STREAM_QUALITY = 60            # JPEG quality 1-100 (lower = less CPU and bandwidth)
SHOW_REJECTED = True           # draw red outlines on square shapes that did NOT decode as a marker
VIEW_IDLE_S = 3                # stop encoding frames this long after the last viewer leaves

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

# Self-test
CHECK_SAMPLE_S = 1.5           # how long the self-test listens to sensors and markers
CRITICAL_SENSORS = ("front",)  # these sensors must work or the robot refuses to move

# Website developer tools (camera view, test mode, checks, operator reset) need this passcode. CHANGE IT.
DEV_PASSCODE = "1234"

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

FONT = cv2.FONT_HERSHEY_SIMPLEX


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def marker_labels(ids):
    return [NAMES.get(i, f"ID {i}") for i in ids]


# ======================= ESP32 LINK =======================
def crc8(data: bytes) -> int:
    """CRC-8, polynomial 0x07, init 0, no reflection. crc8(b"123456789") == 0xF4. Same as the ESP32 firmware."""
    c = 0
    for b in data:
        c ^= b
        for _ in range(8):
            c = ((c << 1) ^ 0x07) & 0xFF if c & 0x80 else (c << 1) & 0xFF
    return c


def find_serial_port():
    """Resolve SERIAL_PORT. 'auto' prefers the USB cable, falls back to the wires."""
    if SERIAL_PORT != "auto":
        return SERIAL_PORT
    import glob
    usb = sorted(glob.glob("/dev/ttyUSB*") + glob.glob("/dev/ttyACM*"))
    return usb[0] if usb else "/dev/serial0"


class ESP:
    def __init__(self):
        import serial                              # imported here so camera-only mode doesn't need it
        self.port = find_serial_port()
        # Do not touch dtr/rts: Linux raises both together on open, which leaves the ESP32 reset circuit idle.
        self.ser = serial.Serial(self.port, BAUD, timeout=0.1)
        log(f"ESP32 link on {self.port}" + (" (USB cable)" if "USB" in self.port or "ACM" in self.port else " (TX/RX wires)"))
        self.lock = threading.Lock()
        self.alive = threading.Event()
        self.audio_done = threading.Event()
        self.lines_ok = 0                          # valid lines received
        self.crc_bad = 0                           # lines received with a wrong checksum (corrupted)
        self.unframed = 0                          # lines with no checksum at all (old firmware or noise)
        self.peer_crc_err = 0                      # times the ESP32 said it got a corrupted line from us
        self.debug_off_sent = False
        threading.Thread(target=self._reader, daemon=True).start()

    def _unframe(self, line):
        """Return the command text if the line is good, else None."""
        if "*" in line:
            body, _, tail = line.rpartition("*")
            try:
                if len(tail) == 2 and crc8(body.encode()) == int(tail, 16):
                    return body
            except ValueError:
                pass
            self.crc_bad += 1
            if self.crc_bad <= 5 or self.crc_bad % 50 == 0:
                log(f"ESP32 line dropped, bad checksum (#{self.crc_bad}): {line!r}")
            return None
        if LINK_CRC:
            self.unframed += 1
            if self.unframed <= 3:
                log(f"ESP32 line has no checksum, ignored: {line!r}  (old v1.1 firmware? set LINK_CRC = False)")
            return None
        return line

    def _reader(self):
        buf = b""
        while True:
            buf += self.ser.read(64)
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                line = raw.decode(errors="ignore").strip()
                if line:
                    body = self._unframe(line)
                    if body is not None:
                        self.lines_ok += 1
                        self._handle(body)

    def _handle(self, line):
        if line.startswith("evt ready") or line == "ok pong":
            self.alive.set()
        elif line.startswith("evt audio_done"):
            self.audio_done.set()
        elif line.startswith("err"):
            if line == "err crc":
                self.peer_crc_err += 1             # the ESP32 received one of our lines damaged
            log("ESP:", line)

    def send(self, cmd):
        data = cmd.encode()
        if LINK_CRC:
            data += b"*%02X" % crc8(data)
        with self.lock:
            self.ser.write(b"\n" + data + b"\n")   # leading newline ends any garbage the ESP32 half-received

    def drive(self, left, right):
        left = max(-255, min(255, int(left)))
        right = max(-255, min(255, int(right)))
        self.send(f"m {left} {right}")     # ESP stops itself if this stops arriving (600 ms)

    def stop(self):
        self.send("s")
        time.sleep(0.02)
        self.send("s")                             # sent twice: a stop must never be lost to one bad byte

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
# detect() returns (corners, ids, rejected)
if hasattr(cv2.aruco, "ArucoDetector"):
    _dict = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
    _det = cv2.aruco.ArucoDetector(_dict, cv2.aruco.DetectorParameters())
    detect = lambda img: _det.detectMarkers(img)[:3]
else:
    _dict = cv2.aruco.Dictionary_get(cv2.aruco.DICT_4X4_50)
    _params = cv2.aruco.DetectorParameters_create()
    detect = lambda img: cv2.aruco.detectMarkers(img, _dict, parameters=_params)[:3]


class Vision:
    def __init__(self):
        self.error = ""                # why the camera is unavailable ("" = camera is fine)
        try:
            self.cam = self._open_camera()
        except Exception as e:         # a dead camera must not stop the website, ESP32 or sensors
            self.cam = None
            self.error = str(e)
            log("CAMERA UNAVAILABLE, continuing without it:", self.error)
        self.running = self.cam is not None
        self.lock = threading.Lock()
        self.markers = {}
        self.stamp = 0.0
        self.frames = 0
        # camera view for the website
        self.jpeg = None               # latest annotated frame, JPEG bytes
        self.jpeg_id = 0
        self.jpeg_time = 0.0
        self.last_view = 0.0           # last time a browser asked for the stream
        self.thread = threading.Thread(target=self._loop, daemon=True)
        if self.cam is not None:
            self.thread.start()

    @staticmethod
    def _release(cam, wait=4):
        """stop + close a camera, but give up after `wait` s. A camera that timed out can block close() forever."""
        def work():
            for fn in (cam.stop, cam.close):
                try:
                    fn()
                except Exception:
                    pass
        t = threading.Thread(target=work, daemon=True)
        t.start()
        t.join(wait)
        if t.is_alive():
            log("Camera release is stuck, abandoning it")

    @staticmethod
    def _grab(cam, timeout=5):
        """capture_array that gives up instead of hanging forever."""
        return cam.wait(cam.capture_array(wait=False), timeout=timeout)

    def _open_camera(self, retries=2):
        from picamera2 import Picamera2
        for attempt in range(1, retries + 1):
            cam = None
            try:
                cam = Picamera2()
                cam.configure(cam.create_preview_configuration(
                    main={"size": RES, "format": "RGB888"}, buffer_count=4))
                cam.start()
                self._grab(cam)                       # prove frames really arrive
                log(f"Camera opened (attempt {attempt})")
                return cam
            except Exception as e:
                log(f"Camera open failed (attempt {attempt}/{retries}): {e!r}")
                if cam is not None:
                    self._release(cam)
                time.sleep(2)
        raise RuntimeError(
            "Could not open the camera. Check: rpicam-hello --list-cameras, "
            "sudo fuser -v /dev/video0, the ribbon cable, and power (vcgencmd get_throttled).")

    def close(self):
        self.running = False
        if self.cam is None:
            return
        if self.thread.is_alive():
            self.thread.join(timeout=3)
        self._release(self.cam)                       # releases the device for the next run

    def _annotate(self, frame, corners, ids, rejected, found, fps):
        h, w = frame.shape[:2]
        if SHOW_REJECTED and rejected is not None and len(rejected) > 0:
            cv2.aruco.drawDetectedMarkers(frame, list(rejected)[:30], borderColor=(0, 0, 255))
        if ids is not None:
            cv2.aruco.drawDetectedMarkers(frame, corners, ids)
        cv2.line(frame, (w // 2, 0), (w // 2, h), (255, 255, 0), 1)     # image centre = straight ahead
        if found:
            y = 22
            for i, m in sorted(found.items(), key=lambda kv: kv[1]["distance"]):
                txt = f"{NAMES.get(i, 'ID ' + str(i))} (id {i}): {m['distance']:.2f} m  off {m['offset']:+.2f}  {m['width']:.0f}px"
                cv2.putText(frame, txt, (8, y), FONT, 0.55, (0, 0, 0), 4)
                cv2.putText(frame, txt, (8, y), FONT, 0.55, (0, 255, 0), 1)
                y += 22
        else:
            cv2.putText(frame, "no markers", (8, 22), FONT, 0.6, (0, 0, 0), 4)
            cv2.putText(frame, "no markers", (8, 22), FONT, 0.6, (0, 0, 255), 2)
        n_rej = 0 if rejected is None else len(rejected)
        info = f"{fps:.0f} fps  rejected shapes: {n_rej}"
        cv2.putText(frame, info, (8, h - 10), FONT, 0.5, (0, 0, 0), 3)
        cv2.putText(frame, info, (8, h - 10), FONT, 0.5, (255, 255, 255), 1)

    def _loop(self):
        last_t, fps, fails = time.time(), 0.0, 0
        while self.running:
            try:
                frame = self._grab(self.cam)
                fails = 0
            except Exception as e:
                fails += 1
                log(f"Camera frame error ({fails}):", repr(e))
                time.sleep(0.5)
                continue
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            corners, ids, rejected = detect(gray)
            found = {}
            if ids is not None:
                half = gray.shape[1] / 2
                for c, i in zip(corners, ids.flatten()):
                    pts = c[0]
                    width = np.mean([np.linalg.norm(pts[k] - pts[(k + 1) % 4]) for k in range(4)])
                    found[int(i)] = {"offset": float((pts[:, 0].mean() - half) / half),
                                     "distance": float(MARKER_SIZE * FOCAL_PX / width),
                                     "width": float(width)}
            now = time.time()
            fps = 0.9 * fps + 0.1 * (1.0 / max(now - last_t, 1e-3))
            last_t = now

            jpeg = None
            if now - self.last_view < VIEW_IDLE_S:      # only draw and encode while someone is watching
                try:
                    self._annotate(frame, corners, ids, rejected, found, fps)
                    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, STREAM_QUALITY])
                    if ok:
                        jpeg = buf.tobytes()
                except Exception as e:                   # a drawing bug must never kill detection
                    log("Camera view error:", repr(e))

            with self.lock:
                self.markers, self.stamp = found, now
                self.frames += 1
                if jpeg is not None:
                    self.jpeg, self.jpeg_id, self.jpeg_time = jpeg, self.frames, now
            time.sleep(0.03)                   # leave CPU for the sensor timing

    def latest(self, max_age=0.6):
        with self.lock:
            return dict(self.markers) if time.time() - self.stamp <= max_age else {}


# ======================= THE ROBOT (state machine) =======================
class Robot:
    def __init__(self):
        self.vision = None
        try:
            self.esp = ESP()
            self.us = Ultrasonics()
            self.vision = Vision()
            self.keys = Keypad()
        except Exception:
            if self.vision is not None:               # free the camera so a fallback can open it
                self.vision.close()
            raise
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
        # test mode and self-test
        self.test_mode = False
        self.test_lock = threading.Lock()
        self.checks = []
        self.checks_time = 0.0
        self.checks_running = False
        self.last_key = ""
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
        return self.test_mode or (self.cancellable and self.cancel.is_set())

    # ---------- request intake (website and keypad both come here) ----------
    def submit(self, kind, table, source="web"):
        if kind not in ("deliver", "call"):
            return False, "Unknown request type"
        if table not in TABLES:
            return False, f"Table must be 1 to {max(TABLES)}"
        if self.test_mode:
            return False, "Test mode is on. Switch it off to take orders"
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
            self.last_key = k                       # shown on the website (keypad test)
            if k in "1234567890":          # keypad 0 = table 10
                kind = "call" if time.time() < call_until else "deliver"
                call_until = 0.0
                self.notice = self.submit(kind, 10 if k == "0" else int(k), "keypad")[1]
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

    # ---------- self-test: runs EVERY check, never stops at the first failure ----------
    def selftest(self):
        with self.test_lock:
            self.checks_running = True
            try:
                results = []

                def add(name, level, detail):
                    results.append({"name": name, "level": level, "detail": detail})

                # ESP32 link
                self.esp.alive.clear()
                for _ in range(6):                      # up to ~9 s: the ESP32 takes ~16 s to boot after power-up
                    self.esp.send("ping")
                    if self.esp.alive.wait(1.5):
                        break
                if self.esp.alive.is_set():
                    if not self.esp.debug_off_sent:     # ESP32 debug chatter off, it slows the link
                        self.esp.debug_off_sent = True
                        self.esp.send("debug 0")
                    bad = f", {self.esp.crc_bad} corrupted lines" if self.esp.crc_bad else ""
                    add("ESP32 link", "warn" if self.esp.crc_bad else "pass",
                        f"Answered ping on {self.esp.port}, checksum {'on' if LINK_CRC else 'OFF'}{bad}")
                elif LINK_CRC and self.esp.unframed:
                    add("ESP32 link", "fail", "ESP32 talks without checksums. Flash firmware v1.2 or set LINK_CRC = False")
                elif self.esp.crc_bad:
                    add("ESP32 link", "fail", f"{self.esp.crc_bad} corrupted lines, none valid. Check GND and wire length")
                else:
                    add("ESP32 link", "fail", "No answer. Check TX/RX wires, GND and baud rate")

                # listen to camera, markers and sensors together
                frames0, t0 = self.vision.frames, time.time()
                readings = {n: [] for n in SENSORS}
                seen = set()
                while time.time() - t0 < CHECK_SAMPLE_S:
                    for n in SENSORS:
                        v = self.us.cm[n]
                        if v is not None:
                            readings[n].append(v)
                    seen.update(self.vision.latest().keys())
                    time.sleep(0.05)
                elapsed = max(time.time() - t0, 1e-3)

                # camera
                got = self.vision.frames - frames0
                if got > 0:
                    add("Camera", "pass", f"{got / elapsed:.0f} fps")
                else:
                    add("Camera", "fail", self.vision.error or "No new frames. Check the ribbon cable and power")

                # kitchen marker and other markers
                others = sorted(i for i in seen if i != KITCHEN_ID)
                extra = f" Also seeing: {', '.join(map(str, others))}" if others else ""
                if KITCHEN_ID in seen:
                    add("Kitchen marker (ID 0)", "pass", "Visible." + extra)
                else:
                    lvl = "fail" if REQUIRE_KITCHEN_MARKER else "warn"
                    add("Kitchen marker (ID 0)", lvl, "Not seen. Park the robot at the kitchen." + extra)

                # ultrasonic sensors, all six
                for n in SENSORS:
                    r = sorted(readings[n])
                    if r:
                        add(f"Ultrasonic {n.replace('_', ' ')}", "pass", f"{r[len(r) // 2]:.0f} cm")
                    else:
                        lvl = "fail" if n in CRITICAL_SENSORS else "warn"
                        add(f"Ultrasonic {n.replace('_', ' ')}", lvl,
                            f"No echo. Check TRIG {SENSORS[n][0]}, ECHO {SENSORS[n][1]}, 5V and the divider")

                self.checks = results
                self.checks_time = time.time()
                for c in results:
                    log(f"CHECK {c['level'].upper():4} {c['name']}: {c['detail']}")
                return results
            finally:
                self.checks_running = False

    def start_checks(self):
        if self.checks_running:
            return False
        self.checks_running = True                  # set now so a second click can't start another
        threading.Thread(target=self.selftest, daemon=True).start()
        return True

    def play_test_sound(self):
        self.esp.play(TRK_HOW_CAN_I_HELP)

    # ---------- test mode (switch on the website) ----------
    def set_test_mode(self, on):
        on = bool(on)
        if on == self.test_mode:
            return
        self.test_mode = on
        if on:
            with self.lock:
                self.queue.clear()
            self.esp.stop()
        log("Test mode", "ON" if on else "OFF")

    def do_test(self):
        if self.state != "TEST":
            self.esp.stop()
            self.current = None
            self.alert = None
            self.notice = ""
            with self.lock:
                self.queue.clear()
            self.set_state("TEST", "Test mode: motors off, orders disabled")
            self.start_checks()
        time.sleep(0.2)

    def leave_test(self):
        self.cancel.clear()
        self.collected.clear()
        self.alert = None
        if self.boot_ok:
            self.set_state("IDLE", "Test mode off. Ready for orders.")
            self.last_activity = time.time()
        else:
            self.boot()

    # ---------- boot ----------
    def boot(self):
        self.set_state("BOOT", "Running self-test")
        checks = self.selftest()
        failed = [c["name"] for c in checks if c["level"] == "fail"]
        warned = [c["name"] for c in checks if c["level"] == "warn"]
        self.notice = ("Warnings: " + ", ".join(warned)) if warned else ""
        if failed:
            self.boot_ok = False
            return self.go_help("Self-test failed: " + ", ".join(failed) + ". See System checks.")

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
                if self.test_mode:
                    self.do_test()
                elif self.state == "TEST":
                    self.leave_test()
                else:
                    handlers[self.state]()
            except Exception as e:                 # never leave the wheels running on a bug
                log("ERROR", repr(e))
                traceback.print_exc()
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
                if self.cancel.is_set() or self.test_mode:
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
            "test_mode": self.test_mode,
            "checks": self.checks,
            "checks_running": self.checks_running,
            "checks_age": int(time.time() - self.checks_time) if self.checks_time else None,
            "last_key": self.last_key,
            "marker_names": marker_labels(sorted(self.vision.latest().keys())),
            "thresholds": {"stop": STOP_CM, "clear": CLEAR_CM},
        }


# ======================= CAMERA-ONLY FALLBACK =======================
class CameraOnly:
    """Used with --camera, or automatically if the robot hardware fails to start."""
    def __init__(self, note=""):
        self.vision = Vision()
        self.note = note
        self.collected, self.reset_flag = threading.Event(), threading.Event()
        self.t0 = time.time()

    def submit(self, kind, table, source="web"):
        return False, "Camera-only mode, robot disabled"

    def request_cancel(self):
        pass

    def set_test_mode(self, on):
        pass

    def start_checks(self):
        return True

    def play_test_sound(self):
        pass

    def status(self):
        ok = self.vision.frames > 0
        return {"state": "CAMERA ONLY", "msg": "Motors and sensors disabled",
                "alert": None, "notice": self.note, "current": None, "queue": [], "sensors": {},
                "markers": sorted(self.vision.latest().keys()),
                "uptime": int(time.time() - self.t0),
                "test_mode": True,
                "checks": [{"name": "Camera", "level": "pass" if ok else "fail",
                            "detail": f"{self.vision.frames} frames captured"}],
                "checks_running": False, "checks_age": 0, "last_key": "",
                "marker_names": marker_labels(sorted(self.vision.latest().keys())),
                "thresholds": {"stop": STOP_CM, "clear": CLEAR_CM}}


# ======================= WEBSITE =======================
app = Flask(__name__)
robot = None


def dev_ok():
    """True if the request carries the developer passcode (header, or ?code= for the video stream)."""
    code = request.headers.get("X-Dev-Code") or request.args.get("code") or ""
    return hmac.compare_digest(code.encode(), DEV_PASSCODE.encode())


def denied():
    return jsonify(ok=False, message="Passcode required"), 403

PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Waitress Robot</title>
<style>
:root{--bg:#f3f5f9;--ink:#0f172a;--mut:#64748b;--line:#e8ecf2;--blue:#2563eb;--green:#15803d;--red:#b91c1c;--amber:#b45309;--grey:#e2e8f0}
*{box-sizing:border-box}
body{margin:0;font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--ink)}
body.offline .wrap{opacity:.55}
.barwrap{position:sticky;top:0;z-index:5;background:#fffffff0;backdrop-filter:blur(6px);border-bottom:1px solid var(--line)}
.bar{max-width:480px;margin:0 auto;padding:10px 14px;display:flex;align-items:center;gap:8px}
.logo{width:30px;height:30px;border-radius:9px;background:#e0e7ff;display:flex;align-items:center;justify-content:center;font-size:1rem}
.sp{flex:1}
.pill{display:inline-flex;align-items:center;gap:6px;border:0;padding:5px 10px;border-radius:999px;font-size:.72rem;font-weight:600;background:var(--grey);color:#334155}
.pill.btn{cursor:pointer}.pill.ok{background:#dcfce7;color:#166534}.pill.bad{background:#fee2e2;color:#991b1b}
body.devmode #modeBtn{background:#fef3c7;color:#92400e}
.dot{width:8px;height:8px;border-radius:50%;background:currentColor;display:inline-block}
.wrap{max-width:480px;margin:0 auto;padding:0 14px 40px}
.card{background:#fff;border-radius:14px;padding:14px;margin:12px 0;box-shadow:0 1px 2px #0f172a14}
.between{display:flex;justify-content:space-between;align-items:flex-start;gap:10px}
.title{font-weight:700;font-size:.98rem}.subt{font-size:.8rem;color:var(--mut);margin-top:3px}
.head{font-weight:700;font-size:1.05rem;margin-top:10px}.sub{font-size:.82rem;color:var(--mut);margin-top:3px}
.tag{display:inline-block;padding:2px 9px;border-radius:999px;font-size:.7rem;font-weight:700;letter-spacing:.04em;background:var(--grey);color:#334155}
.tag.IDLE{background:#dcfce7;color:#166534}.tag.NAVIGATING{background:#dbeafe;color:#1e40af}
.tag.ARRIVED{background:#ccfbf1;color:#115e59}.tag.RETURNING{background:#ede9fe;color:#5b21b6}
.tag.HELP{background:#fee2e2;color:#b91c1c}.tag.TEST,.tag.CAMERA,.tag.amber{background:#fef3c7;color:#92400e}
.tags{display:flex;gap:6px;flex-wrap:wrap}
.sw{display:flex;flex-direction:column;align-items:flex-end;gap:4px;font-size:.72rem;color:var(--mut);cursor:pointer}
.sw input{display:none}
.track{width:42px;height:24px;border-radius:999px;background:#cbd5e1;position:relative;transition:.15s}
.track:after{content:"";position:absolute;top:3px;left:3px;width:18px;height:18px;border-radius:50%;background:#fff;transition:.15s}
.sw input:checked+.track{background:var(--amber)}.sw input:checked+.track:after{left:21px}
.b{border:0;border-radius:10px;padding:13px 12px;font-size:1rem;font-weight:600;color:#fff;background:var(--blue);cursor:pointer}
.b.green{background:var(--green)}.b.red{background:var(--red)}.b.grey{background:var(--grey);color:#1e293b}
.b.outline{background:#fff;color:#1e293b;border:1px solid #cbd5e1}.b.wide{width:100%}.b:disabled{opacity:.6}
.b.sm{padding:8px 12px;font-size:.85rem}
.grid{display:grid;grid-template-columns:repeat(5,1fr);gap:8px;margin-top:10px}.grid .b{padding:14px 0;font-size:1.05rem}
.testing .orders .b{background:var(--grey);color:#64748b;pointer-events:none}
.two{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:8px}
.alert{display:none;gap:10px;align-items:flex-start;background:#fee2e2;border:1px solid #fecaca;color:#991b1b;font-size:.9rem}
#cam{width:100%;aspect-ratio:4/3;border-radius:10px;margin-top:10px;background:#0f172a;object-fit:contain;display:block}
.chips{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px}
.chip{padding:3px 10px;border-radius:999px;font-size:.72rem;font-weight:600;background:#dcfce7;color:#166534}
.chip.none{background:var(--grey);color:#475569}.chip.bring{background:#dbeafe;color:#1e40af}
.chip.call{background:#dcfce7;color:#166534}.chip.now{background:#fff;border:1px solid #94a3b8;color:#334155}
.crow{display:flex;align-items:center;gap:10px;padding:8px 0;border-top:1px solid var(--line);font-size:.9rem}
.crow:first-child{border-top:0}.cname{flex:1}
.cdet{font:600 .75rem ui-monospace,Menlo,monospace;text-align:right;max-width:55%}
.cdet.pass{color:#166534}.cdet.warn{color:#92400e}.cdet.fail{color:#b91c1c}
.ico{width:20px;height:20px;border-radius:50%;display:inline-flex;align-items:center;justify-content:center;font-size:.72rem;font-weight:800;flex:none;background:var(--grey)}
.ico.pass{background:#dcfce7;color:#166534}.ico.warn{background:#fef3c7;color:#92400e}.ico.fail{background:#fecaca;color:#991b1b}
.spin{display:none;width:11px;height:11px;border:2px solid #94a3b8;border-top-color:transparent;border-radius:50%;animation:sp .8s linear infinite;margin-right:6px;vertical-align:-1px}
@keyframes sp{to{transform:rotate(360deg)}}
.diag{display:grid;grid-template-columns:1fr 1.2fr 1fr;gap:12px 8px;align-items:center;justify-items:center;padding:16px 8px;margin-top:10px;background:#f8fafc;border:1px solid var(--line);border-radius:12px}
.fl{grid-area:1/1}.f{grid-area:1/2}.fr{grid-area:1/3}.l{grid-area:2/1}.robot{grid-area:2/2}.r{grid-area:2/3}.bk{grid-area:3/2}
.p{padding:3px 9px;border-radius:999px;font:600 .72rem ui-monospace,Menlo,monospace;white-space:nowrap}
.p.ok{background:#dcfce7;color:#166534}.p.warn{background:#fef3c7;color:#92400e}.p.bad{background:#fee2e2;color:#991b1b}
.robot{width:74px;height:66px;border:2px solid var(--blue);border-radius:12px;background:#fff;color:var(--blue);display:flex;flex-direction:column;align-items:center;justify-content:center;font-size:.62rem;font-weight:700;letter-spacing:.06em}
.robot.help{border-color:var(--red);color:var(--red)}.robot .arrow{font-size:.9rem}
input.code{flex:1;min-width:0;padding:11px;border:1px solid #cbd5e1;border-radius:10px;font-size:1rem}
.dev,.only-test{display:none}
body.devmode .dev{display:block}body.testing .only-test{display:inline-block}
.lockedonly{display:block}body.devmode .lockedonly{display:none}
</style></head><body>
<header class="barwrap"><div class="bar">
 <div class="logo">🤖</div><b>Waitress Robot</b><span class="sp"></span>
 <span class="pill ok" id="conn"><i class="dot"></i><span id="connTxt">Online</span></span>
 <button class="pill btn" id="modeBtn" onclick="modeClick()">🔒 Developer</button>
</div></header>
<div class="wrap">

<div class="card">
 <div class="between">
  <div class="tags"><span class="tag" id="stateTag">...</span><span class="tag amber only-test">motors off</span></div>
  <label class="sw"><span>Test mode</span><input type="checkbox" id="testSwitch" onchange="toggleTest(this)"><span class="track"></span></label>
 </div>
 <div class="head" id="msg">Connecting...</div>
 <div class="sub" id="sub"></div>
 <div class="sub" id="notice"></div>
 <div class="sub" id="flash" style="color:#1e40af"></div>
</div>

<div class="card alert" id="alert"><span class="ico fail">!</span><span id="alertTxt"></span></div>

<div class="card dev">
 <div class="between"><div class="title">Camera view</div><button class="b grey sm" id="camBtn" onclick="toggleCam()">Hide</button></div>
 <img id="cam" alt="camera view">
 <div class="chips" id="chips"></div>
 <div class="subt">Green outline = detected marker &middot; Red = shape that did not decode &middot; Yellow line = straight ahead</div>
</div>

<div class="orders">
 <div class="card">
  <div class="between"><div class="title">Bring my order to table</div><span class="tag amber only-test">motors off</span></div>
  <div class="subt">Send plated food from the kitchen to your table</div>
  <div class="grid" id="deliver"></div>
 </div>
 <div class="card">
  <div class="between"><div class="title">Call the robot to table</div><span class="tag amber only-test">motors off</span></div>
  <div class="subt">Summon the robot for dish pickup or assistance</div>
  <div class="grid" id="call"></div>
 </div>
</div>

<div class="card">
 <button class="b green wide" onclick="act('ok')">I collected my order</button>
 <div class="two"><button class="b red" onclick="act('cancel')">Cancel</button>
 <button class="b grey" id="resetBtn" onclick="devAct('reset')">🔒 Operator reset</button></div>
</div>

<div class="card">
 <div class="between"><div class="title">Queue</div><span class="subt" id="qcount"></span></div>
 <div class="chips" id="queue"></div>
</div>

<div class="card lockedonly" id="devCard">
 <div class="between">
  <div><div class="title">Developer tools</div>
  <div class="subt">Passcode required to change test mode, view the camera, or run checks.</div></div>
  <button class="b outline sm" onclick="openUnlock()">Unlock</button>
 </div>
 <div id="unlockBox" style="display:none;margin-top:10px;gap:8px">
  <input class="code" id="codeIn" type="password" inputmode="numeric" placeholder="Passcode" autocomplete="off" onkeydown="if(event.key==='Enter')unlock()">
  <button class="b sm" onclick="unlock()">Enter</button>
 </div>
</div>

<div class="card dev">
 <div class="between"><div class="title">System checks</div>
  <button class="b outline sm" id="runBtn" onclick="devAct('checks')"><span class="spin" id="spin"></span><span id="runTxt">Run all checks</span></button></div>
 <div class="subt" id="checksInfo">No checks run yet</div>
 <div id="checks" style="margin-top:6px"></div>
</div>

<div class="card dev">
 <div class="title">Live readings</div>
 <div class="diag" id="diag">
  <span class="p fl" id="p_front_left"></span><span class="p f" id="p_front"></span><span class="p fr" id="p_front_right"></span>
  <span class="p l" id="p_left"></span>
  <div class="robot" id="robotBox"><span class="arrow">&#9650;</span><span id="robotLbl">ROBOT</span></div>
  <span class="p r" id="p_right"></span><span class="p bk" id="p_back"></span>
 </div>
 <div class="subt" id="noSens" style="display:none">No ultrasonic sensors in this mode</div>
 <div class="subt">Green = clear &middot; Amber = close &middot; Red = blocked. No echo = nothing within about 2 m, or the sensor is not wired.</div>
 <div class="between" style="margin-top:10px;align-items:center">
  <span class="subt" id="keyline">Last keypad key: none</span>
  <button class="b grey sm" onclick="devAct('audio')">🔊 Play test sound</button></div>
</div>

<div class="subt" style="text-align:center;margin-top:18px">Waitress Robot __VERSION__</div>
</div>
<script>
const $=id=>document.getElementById(id);
const HINT={BOOT:'Starting up, please wait',IDLE:'Tap a table number below',NAVIGATING:'On its way, please wait',
 ARRIVED:"Tap 'I collected my order' when done",RETURNING:'Heading back to the kitchen',
 HELP:'Stopped. Staff action needed',TEST:'Motors disabled. Safe to inspect sensors','CAMERA ONLY':'Robot hardware is not running'};
const SN=['front_left','front','front_right','left','right','back'];
let code=sessionStorage.getItem('devcode')||'',camOn=true,lastOk=Date.now(),flashT=null;

function flash(m){$('flash').textContent=m||'';clearTimeout(flashT);if(m)flashT=setTimeout(()=>{$('flash').textContent='';},4000);}
async function post(url,body){
 const r=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json','X-Dev-Code':code},body:JSON.stringify(body||{})});
 const j=await r.json().catch(()=>({message:'Bad reply'}));
 if(r.status===403){lockDev();}
 return j;}
function applyMode(){
 const dev=!!code;
 document.body.classList.toggle('devmode',dev);
 $('modeBtn').textContent=dev?'Dev':'🔒 Developer';
 $('resetBtn').textContent=dev?'Operator reset':'🔒 Operator reset';
 const img=$('cam');
 if(dev&&camOn){if(!img.getAttribute('src'))img.src='/video?code='+encodeURIComponent(code)+'&t='+Date.now();}
 else img.removeAttribute('src');}
function lockDev(){code='';sessionStorage.removeItem('devcode');applyMode();}
function modeClick(){if(code){lockDev();flash('Developer tools locked');}else openUnlock();}
function openUnlock(){$('unlockBox').style.display='flex';$("codeIn").focus();$('devCard').scrollIntoView({behavior:'smooth',block:'center'});}
async function unlock(){
 const c=$("codeIn").value;
 const r=await fetch('/api/unlock',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({code:c})});
 if(r.ok){code=c;sessionStorage.setItem('devcode',c);$('codeIn').value='';$('unlockBox').style.display='none';
  flash('Developer tools unlocked');applyMode();poll();}
 else{flash('Wrong passcode');}}
function toggleCam(){camOn=!camOn;$('camBtn').textContent=camOn?'Hide':'Show';applyMode();}
async function toggleTest(el){
 if(!code){el.checked=!el.checked;openUnlock();flash('Unlock developer tools to change test mode');return;}
 const j=await post('/api/testmode',{on:el.checked});flash(j.message);poll();}
async function devAct(a){
 if(!code){openUnlock();flash('Passcode required');return;}
 const j=await post('/api/'+a);flash(j.message);poll();}
async function act(a){const j=await post('/api/'+a);flash(j.message);}
async function order(kind,t){const j=await post('/api/order',{kind:kind,table:t});flash(j.message);poll();}
function mk(id,kind,cls){const box=$(id);
 for(let t=1;t<=10;t++){const b=document.createElement('button');b.className='b '+cls;b.textContent=t;
 b.onclick=()=>order(kind,t);box.appendChild(b);}}
function setConn(ok){$('conn').className='pill '+(ok?'ok':'bad');$('connTxt').textContent=ok?'Online':'Robot offline';
 document.body.classList.toggle('offline',!ok);}
function chip(text,cls){const c=document.createElement('span');c.className='chip '+cls;c.textContent=text;return c;}
function checkRow(c){const d=document.createElement('div');d.className='crow';
 const i=document.createElement('span');i.className='ico '+c.level;i.textContent=c.level==='pass'?'\u2713':(c.level==='fail'?'\u2715':'!');
 const n=document.createElement('span');n.className='cname';n.textContent=c.name;
 const t=document.createElement('span');t.className='cdet '+c.level;t.textContent=c.detail;
 d.append(i,n,t);return d;}
function trip(r){return (r[0]==='deliver'?'Bring':'Call')+' \u2192 Table '+r[1];}
function sensors(s){
 const ss=s.sensors||{},has=Object.keys(ss).length>0;
 $('diag').style.display=has?'grid':'none';$('noSens').style.display=has?'none':'block';
 if(!has)return;
 const th=s.thresholds||{stop:30,clear:60};
 SN.forEach(n=>{const el=$('p_'+n),v=ss[n];let c,t;
  if(v===null||v===undefined){c='bad';t='No echo';}
  else{t=v+' cm';c=v<th.stop?'bad':(v<th.clear?'warn':'ok');}
  el.className='p '+({front_left:'fl',front:'f',front_right:'fr',left:'l',right:'r',back:'bk'}[n])+' '+c;el.textContent=t;});
 const help=s.state==='HELP';
 $('robotBox').className='robot'+(help?' help':'');
 $('robotLbl').textContent=help?'HELP':(s.state==='TEST'?'TEST':'ROBOT');}
async function poll(){
 try{
  const s=await (await fetch('/api/status')).json();
  lastOk=Date.now();setConn(true);
  const tag=$('stateTag');tag.textContent=s.state;tag.className='tag '+s.state.split(' ')[0];
  $('msg').textContent=s.msg||'';
  $('sub').textContent=HINT[s.state]||'';
  $('notice').textContent=s.notice||'';
  const a=$('alert');a.style.display=s.alert?'flex':'none';$('alertTxt').textContent=s.alert||'';
  $('testSwitch').checked=!!s.test_mode;
  document.body.classList.toggle('testing',!!s.test_mode);
  const ch=$('chips');ch.replaceChildren();
  const names=s.marker_names||s.markers||[];
  if(names.length)names.forEach(n=>ch.appendChild(chip(n,'')));else ch.appendChild(chip('No markers','none'));
  const q=$('queue');q.replaceChildren();
  if(s.current)q.appendChild(chip('Now: '+trip(s.current),'now'));
  s.queue.forEach(r=>q.appendChild(chip(trip(r),r[0]==='deliver'?'bring':'call')));
  $('qcount').textContent=s.queue.length?(s.queue.length+' pending'):(s.current?'':'Queue empty');
  const box=$('checks');box.replaceChildren();(s.checks||[]).forEach(c=>box.appendChild(checkRow(c)));
  $('checksInfo').textContent=s.checks_running?'Running checks...':
   (s.checks_age===null||s.checks_age===undefined?'No checks run yet':'Last run '+s.checks_age+' s ago');
  $('spin').style.display=s.checks_running?'inline-block':'none';
  $('runTxt').textContent=s.checks_running?'Running':'Run all checks';
  $('runBtn').disabled=!!s.checks_running;
  sensors(s);
  $('keyline').textContent='Last keypad key: '+(s.last_key||'none');
 }catch(e){setConn(false);$('sub').textContent='Last update '+Math.round((Date.now()-lastOk)/1000)+' s ago';}}
mk('deliver','deliver','');mk('call','call','green');applyMode();
if(code)post('/api/unlock',{code:code});
poll();setInterval(poll,1000);
</script></body></html>"""


@app.get("/robot_old")
def robot_console_old():
    resp = Response(PAGE.replace("__VERSION__", VERSION), mimetype="text/html")
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/video")
def video():
    """Live annotated camera view (MJPEG). Frames are only drawn while a browser is watching."""
    if not dev_ok():
        return Response("Passcode required", status=403)
    def gen():
        sent = -1
        while True:
            v = robot.vision
            v.last_view = time.time()
            with v.lock:
                jpg, jid, jt = v.jpeg, v.jpeg_id, v.jpeg_time
            if jpg is not None and jid != sent and time.time() - jt < 2:
                sent = jid
                yield (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                       + str(len(jpg)).encode() + b"\r\n\r\n" + jpg + b"\r\n")
            time.sleep(0.08)
    resp = Response(gen(), mimetype="multipart/x-mixed-replace; boundary=frame")
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/api/status")
def api_status():
    return jsonify(robot.status())


@app.post("/api/order")
def api_order():
    data = request.get_json(silent=True) or {}
    try:
        table = int(data.get("table"))
    except (TypeError, ValueError):
        return jsonify(ok=False, message=f"Table must be 1 to {max(TABLES)}")
    ok, msg = robot.submit(data.get("kind"), table, "web")
    return jsonify(ok=ok, message=msg)


@app.post("/api/unlock")
def api_unlock():
    code = str((request.get_json(silent=True) or {}).get("code", ""))
    if hmac.compare_digest(code.encode(), DEV_PASSCODE.encode()):
        return jsonify(ok=True, message="Unlocked")
    return jsonify(ok=False, message="Wrong passcode"), 403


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
    if not dev_ok():
        return denied()
    robot.reset_flag.set()
    return jsonify(ok=True, message="Reset requested")


@app.post("/api/testmode")
def api_testmode():
    if not dev_ok():
        return denied()
    on = bool((request.get_json(silent=True) or {}).get("on"))
    robot.set_test_mode(on)
    return jsonify(ok=True, message="Test mode on. Motors off." if on else "Test mode off")


@app.post("/api/checks")
def api_checks():
    if not dev_ok():
        return denied()
    started = robot.start_checks()
    return jsonify(ok=started, message="Running all checks..." if started else "Checks already running")


@app.post("/api/audio")
def api_audio():
    if not dev_ok():
        return denied()
    robot.play_test_sound()
    return jsonify(ok=True, message="Playing test sound")


import webui
webui.register(app, lambda: robot, lambda: dev_ok(), TABLES, VERSION)
import console
console.register(app, lambda: robot, lambda: dev_ok(), sys.modules[__name__])


if __name__ == "__main__":
    log(f"Waitress Robot {VERSION}")
    log(f"Running file: {__file__}")
    import socket
    _probe = socket.socket()
    _probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        _probe.bind(("0.0.0.0", WEB_PORT))
    except OSError:
        log(f"STOP: port {WEB_PORT} is already in use. An OLD copy of the script is still running, "
            f"which is why the website never changes. Run:  sudo fuser -k {WEB_PORT}/tcp  then start again.")
        sys.exit(1)
    finally:
        _probe.close()
    camera_only = "--camera" in sys.argv
    note = ""
    if not camera_only:
        try:
            robot = Robot()
        except Exception as e:
            traceback.print_exc()
            note = f"Robot hardware failed to start ({e}). Showing camera only."
            log(note)
            camera_only = True
    if camera_only:
        robot = CameraOnly(note)

    threading.Thread(target=lambda: app.run(host="0.0.0.0", port=WEB_PORT, threaded=True, use_reloader=False),
                     daemon=True).start()
    try:
        if camera_only:
            log("Camera-only mode. Open http://<pi-ip>:5000  (Ctrl+C to quit)")
            while True:
                m = robot.vision.latest()
                log("Markers:", {i: f"{v['distance']:.2f} m, off {v['offset']:+.2f}" for i, v in m.items()} or "none")
                time.sleep(1)
        else:
            robot.run()
    except KeyboardInterrupt:
        pass
    finally:
        if not camera_only:
            robot.esp.stop()
        robot.vision.close()
