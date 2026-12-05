"""console.py - Robot console v2, served at /robot. Keep it next to waitress_pi.py (and webui.py).
  - run every check on its own (ESP32, audio, camera, marker 0, each ultrasonic sensor, keypad) or all at once
  - test each motor (left, right, both, spin) with a speed and a time limit
  - ArUco debug: type a marker number and watch whether the camera sees it, how far, which side
  - navigation test: type a marker number and the robot searches for it, drives to it and stops
  - background monitor: ESP32, audio, camera and every ultrasonic sensor are re-checked all the time
    (failing ones sooner). A critical failure stops the robot; it restarts by itself when the hardware answers again.
It plugs into waitress_pi.py without changing the Robot code: register() adds small hooks (see _hook)."""
import json
import re
import threading
import time
import collections

from flask import Response, jsonify, request

EXPECTED_TRACKS = 25      # same number as EXPECTED_TRACKS in the ESP32 firmware
NAV_TIMEOUT_S = 120       # a navigation test is cancelled after this long

# ---- continuous monitoring (change freely) ----
MON_OK_S = 10             # a healthy check is repeated this often
MON_BAD_S = 3             # a failing check is repeated this often
MON_AUDIO_S = 60          # the audio check talks to the DFPlayer, so it runs less often when healthy
MON_FAILS = 3             # this many failures in a row on a CRITICAL check stops the robot
MON_RETRY_S = 15          # while stopped, the start-up is retried at most this often once the hardware answers again
MON_SENSOR_WINDOW_S = 60  # a sensor that worked but hears nothing for this long is flagged (open space, or it died)
MON_SENSOR_FIRST_S = 5    # a sensor that has never given a valid echo counts as failed after this long
AUTO_ALERTS = ("Self-test failed", "Hardware fault")   # robot stops with these reasons are retried automatically
SEND_OK = re.compile(r"^(t\d{1,2}|table [1-5]|arrived|excuse|lost|returning|coming|lowbat|\+|-|stopaudio|pause|resume)$")


def rxlog(esp):
    """The (time, line) log of everything the ESP32 has said. Created on first use."""
    return esp.__dict__.setdefault("rx", collections.deque(maxlen=150))


def _hook(mod):
    """Adds what the console needs, once: ESP reply log, keypad press counter, nav-test abort rule."""
    E, K, R = mod.ESP, mod.Keypad, mod.Robot
    if getattr(E, "_console", False):
        return
    e_init, e_handle, k_get, r_aborted, r_help = E.__init__, E._handle, K.get, R.aborted, R.go_help

    def init(self, *a, **k):
        rxlog(self)
        e_init(self, *a, **k)

    def handle(self, line):
        rxlog(self).append((time.time(), line))
        e_handle(self, line)

    def get(self):
        key = k_get(self)
        if key:
            self.presses, self.last = getattr(self, "presses", 0) + 1, key
        return key

    def aborted(self):                                  # in a navigation test only Stop (or leaving test mode) aborts
        if getattr(self, "fault", None):                # the monitor found a hardware fault: stop everything
            return True
        if getattr(self, "navtest", False):
            return self.cancel.is_set() or not self.test_mode
        return r_aborted(self)

    def go_help(self, reason):                          # while a fault is active, say what the fault is
        fault = getattr(self, "fault", None)
        r_help(self, ("Hardware fault: " + fault) if fault else reason)

    E.__init__, E._handle, K.get, R.aborted, R.go_help, E._console = init, handle, get, aborted, go_help, True


def register(app, get_robot, dev_ok, mod):
    _hook(mod)
    S = mod.SENSORS
    no = lambda: (jsonify(ok=False, message="Passcode required"), 403)
    hw = lambda r: hasattr(r, "esp")

    class T:                                            # console state
        results, running = {}, set()
        motor, motor_result, nav = None, "", None
        stop = threading.Event()

    # ---------- checks ----------
    def ask(r, cmd, prefixes, timeout=1.5):
        t0 = time.time()
        r.esp.send(cmd)
        while time.time() - t0 < timeout:
            for ts, line in list(rxlog(r.esp)):
                if ts >= t0 and line.lower().startswith(prefixes):
                    return line
            time.sleep(0.05)
        return None

    def chk_esp(r):
        r.esp.alive.clear()
        for _ in range(3):
            r.esp.send("ping")
            if r.esp.alive.wait(1.5):
                break
        if not r.esp.alive.is_set():
            return "fail", "No answer. Check TX/RX wires, GND and baud rate"
        line = ask(r, "status", ("ok status",))
        kv = dict(re.findall(r"(\w+)=(\S+)", line or ""))
        return "pass", ("Answered ping" if not kv else f"Answered. Noise lines {kv.get('noise', '?')}, up {kv.get('up', '?')}")

    def chk_audio(r):
        line = ask(r, "d", ("ok audio", "err audio"), 4)
        if not line:
            return "fail", "ESP32 did not reply"
        if line.lower().startswith("err"):
            return "fail", line[4:]
        n = re.search(r"(\d+) tracks", line)
        if n and int(n.group(1)) < EXPECTED_TRACKS:
            return "warn", f"Works, but only {n.group(1)} tracks on the SD card (expected {EXPECTED_TRACKS})"
        return "pass", line[3:]

    def chk_camera(r):
        f0, t0 = r.vision.frames, time.time()
        time.sleep(1.5)
        n = r.vision.frames - f0
        return ("pass", f"{n / (time.time() - t0):.0f} fps") if n else ("fail", "No new frames. Check the ribbon cable and power")

    def chk_kitchen(r):
        end = time.time() + 2.5
        while time.time() < end:
            m = r.vision.latest().get(mod.KITCHEN_ID)
            if m:
                return "pass", f"Visible, {m['distance']:.2f} m away"
            time.sleep(0.1)
        return "fail", "Not seen. Point the camera at marker 0 (watch the camera view)"

    def chk_us(name):
        def f(r):
            vals, tiny, end = [], 0, time.time() + 1.5
            while time.time() < end:
                x = r.us.cm[name]
                if x is not None:
                    if x >= 2:                                  # an HC-SR04 cannot measure under about 2 cm
                        vals.append(x)
                    else:
                        tiny += 1
                time.sleep(0.05)
            if vals:
                vals.sort()
                return "pass", f"{vals[len(vals) // 2]:.0f} cm"
            if tiny:
                return "fail", "Reads 0 cm, which is not a real echo. The ECHO line is noisy or floating: check 5V power, the divider and GND"
            return "fail", f"No echo. Check TRIG {S[name][0]}, ECHO {S[name][1]}, 5V and the divider"
        return f

    def chk_keypad(r):
        n0, end = getattr(r.keys, "presses", 0), time.time() + 10
        while time.time() < end:
            if getattr(r.keys, "presses", 0) > n0:
                return "pass", f"Key '{getattr(r.keys, 'last', '?')}' received"
            time.sleep(0.1)
        return "fail", "No key pressed in 10 s. Check the keypad wires"

    CHECKS = ([("esp", "ESP32 link", "Ping and status over the serial wires"), ("audio", "Audio (DFPlayer)", "SD card and track count"),
               ("camera", "Camera", "Frames per second"), ("kitchen", "Kitchen marker (ID 0)", "ArUco sees marker 0")]
              + [("us_" + n, "Ultrasonic " + n.replace("_", " "), f"TRIG {t}, ECHO {e}") for n, (t, e) in S.items()]
              + [("keypad", "Keypad", "Press any key within 10 s")])
    RUN = {"esp": chk_esp, "audio": chk_audio, "camera": chk_camera, "kitchen": chk_kitchen, "keypad": chk_keypad,
           **{"us_" + n: chk_us(n) for n in S}}

    def start_checks(cid):
        r = get_robot()
        ids = [c[0] for c in CHECKS if c[0] != "keypad"] if cid == "all" else [cid]
        if cid != "all" and cid not in RUN:
            return False, "Unknown check"
        if T.running and (cid == "all" or cid in T.running):
            return False, "A check is already running"

        def work():
            for i in ids:
                T.running.add(i)
                try:
                    res = RUN[i](r) if hw(r) or i in ("camera", "kitchen") else ("fail", "Robot hardware is not running (camera-only mode)")
                except Exception as e:
                    res = ("fail", "Error: " + repr(e))
                T.results[i] = {"level": res[0], "detail": res[1], "t": time.time()}
                T.running.discard(i)
        threading.Thread(target=work, daemon=True).start()
        return True, "Running all checks..." if cid == "all" else "Running..."

    # ---------- motors and navigation ----------
    def busy():
        return bool(T.motor or (T.nav and not T.nav.get("ended")))

    def guard(r):
        if not hw(r):
            return "Robot hardware is not running"
        if not r.test_mode:
            return "Switch Test mode on first. Motors only move in test mode"
        if busy():
            return "Something is already moving. Press Stop first"
        return None

    def start_motors(left, right, secs):
        r = get_robot()
        err = guard(r)
        if err:
            return False, err
        left, right = max(-255, min(255, int(left))), max(-255, min(255, int(right)))
        secs = max(0.2, min(5.0, float(secs)))
        T.stop.clear()
        T.motor, T.motor_result = {"left": left, "right": right, "end": time.time() + secs}, ""

        def work():
            t0 = time.time()
            try:
                while time.time() - t0 < secs and not T.stop.is_set() and r.test_mode:
                    r.esp.drive(left, right)
                    time.sleep(0.1)
            except Exception as e:
                T.motor_result = "Error: " + repr(e)
            finally:
                try:
                    r.esp.stop()
                except Exception:
                    pass
                if not T.motor_result:
                    acks = sum(1 for ts, ln in list(rxlog(r.esp)) if ts >= t0 and ln.lower().startswith("ok driving"))
                    T.motor_result = (f"Drove for {time.time() - t0:.1f} s. The ESP32 acknowledged {acks} drive commands." if acks
                                      else "The ESP32 did not acknowledge any drive command. Check the serial link (ESP32 link check).")
                T.motor = None
        threading.Thread(target=work, daemon=True).start()
        return True, f"Left {left}, right {right} for {secs:g} s"

    def start_nav(target):
        r = get_robot()
        err = guard(r)
        if err:
            return False, err
        if target != mod.KITCHEN_ID and target not in mod.TABLES:
            return False, f"Marker must be 0 to {max(mod.TABLES)}"
        T.stop.clear()
        r.cancel.clear()
        T.nav = {"target": target, "started": time.time(), "ended": None, "result": None, "dist": None}

        def work():
            r.navtest = True
            timer = threading.Timer(NAV_TIMEOUT_S, r.cancel.set)
            timer.start()
            try:
                res = r.navigate_to(target, cancellable=True)     # the same code a real delivery uses
            except Exception as e:
                res = "error: " + repr(e)
            finally:
                timer.cancel()
                try:
                    r.esp.stop()
                except Exception:
                    pass
                r.navtest = False
                r.cancel.clear()
            m = r.vision.latest().get(target)
            T.nav.update(result=res, dist=round(m["distance"], 2) if m else None, ended=time.time())
        threading.Thread(target=work, daemon=True).start()
        return True, f"Searching for marker {target}..."

    # ---------- continuous monitoring ----------
    T.auto, T.fault_trip, T.fault_helped, T.last_retry, T.t0 = True, False, False, 0.0, 0.0
    LV, LAST, TINY, ST = {n: 0.0 for n in S}, {n: 0.0 for n in S}, {n: 0.0 for n in S}, {}
    LABEL = {c[0]: c[1] for c in CHECKS}
    say = getattr(mod, "log", print)

    def mon_esp(r):
        return ("pass", "Answers ping") if ask(r, "ping", ("ok pong",), 1.0) else ("fail", "No answer to ping")

    def mon_camera(r):
        age = time.time() - r.vision.stamp
        return ("pass", "Frames arriving") if age < 3 else ("fail", f"No new frame for {min(age, 999):.0f} s")

    def mon_us(name):
        def f(r):
            now = time.time()
            if now - r.us.stamp[name] > 3:
                return "fail", "The sensor reading loop has stalled"
            if LV[name]:                                        # it has given a valid echo before
                quiet = now - LV[name]
                if quiet <= MON_SENSOR_WINDOW_S:
                    return "pass", f"{LAST[name]:.0f} cm"
                return "warn", f"No echo for {quiet:.0f} s (nothing in range, or the sensor died)"
            if now - T.t0 < MON_SENSOR_FIRST_S:
                return "warn", "Waiting for the first echo..."
            if TINY[name]:
                return "fail", "Reads 0 cm, not a real echo. Check 5V, the divider and GND"
            return "fail", f"No echo. Check TRIG {S[name][0]}, ECHO {S[name][1]}, 5V and the divider"
        return f

    MON = {"esp": mon_esp, "camera": mon_camera, "audio": chk_audio, **{"us_" + n: mon_us(n) for n in S}}

    def run_mon(r, cid, now):
        try:
            lvl, det = MON[cid](r)
        except Exception as e:
            lvl, det = "fail", "Error: " + repr(e)
        st = ST.setdefault(cid, {"fails": 0, "oks": 0})
        st["fails"] = st["fails"] + 1 if lvl == "fail" else 0
        st["oks"] = 0 if lvl == "fail" else st["oks"] + 1
        old = T.results.get(cid, {}).get("level")
        T.results[cid] = {"level": lvl, "detail": det, "t": time.time(), "auto": True, "fails": st["fails"]}
        if old != lvl:
            say(f"MONITOR {LABEL[cid]}: {old or 'new'} -> {lvl} ({det})")
        return lvl

    def react(r, now):
        if not hw(r):
            return
        fault = getattr(r, "fault", None)
        if fault and r.state == "HELP":
            T.fault_helped = True
        elif fault and T.fault_helped:                          # the operator pressed reset
            r.fault, T.fault_helped, T.fault_trip = None, False, False
        if r.test_mode or r.state in ("BOOT", "TEST"):
            return
        crit = ["esp", "camera"] + ["us_" + n for n in getattr(mod, "CRITICAL_SENSORS", ("front",))]
        bad = [c for c in crit if ST.get(c, {}).get("fails", 0) >= MON_FAILS]
        if r.state != "HELP":
            if bad and not getattr(r, "fault", None):
                why = "; ".join(f"{LABEL[c]}: {T.results[c]['detail']}" for c in bad)
                T.fault_trip, T.fault_helped = r.state != "IDLE", False
                say("MONITOR: stopping the robot -", why)
                r.fault = why + (". Stopped mid-trip: check the robot, then press Operator reset" if T.fault_trip else "")
                r.cancel.set()
                try:
                    r.esp.stop()
                except Exception:
                    pass
                if r.state == "IDLE":
                    r.go_help(r.fault)
            return
        healthy = not bad and all(ST.get(c, {}).get("oks", 0) >= 2 for c in crit)
        if healthy and (r.alert or "").startswith(AUTO_ALERTS) and not T.fault_trip and now - T.last_retry > MON_RETRY_S:
            T.last_retry = now
            say("MONITOR: the hardware answers again, retrying the start-up")
            r.fault = None
            r.cancel.clear()
            r.reset_flag.set()

    def monitor():
        due = {}
        while True:
            time.sleep(0.25)
            r = get_robot()
            if r is None:
                continue
            now = time.time()
            if not T.t0:
                T.t0 = now
            if hw(r):
                for n in S:                                     # remember the last valid echo of every sensor
                    x = r.us.cm.get(n)
                    if x is not None:
                        if x >= 2:
                            LV[n], LAST[n] = now, x
                        else:
                            TINY[n] = now
            if not T.auto:
                continue
            for cid in MON:
                if (not hw(r) and cid != "camera") or now < due.get(cid, 0) or cid in T.running:
                    continue
                lvl = run_mon(r, cid, now)
                ok_s = MON_AUDIO_S if cid == "audio" else MON_OK_S
                bad_s = max(MON_BAD_S, 10) if cid == "audio" else MON_BAD_S
                due[cid] = time.time() + (bad_s if lvl == "fail" else ok_s)
            try:
                react(r, time.time())
            except Exception as e:
                say("MONITOR error:", repr(e))
    threading.Thread(target=monitor, daemon=True).start()

    # ---------- routes ----------
    @app.get("/robot")
    def c_page():
        cfg = dict(checks=[dict(id=i, label=l, hint=h) for i, l, h in CHECKS], sensors=S, kitchen=mod.KITCHEN_ID,
                   tables=list(mod.TABLES), names={str(k): v for k, v in mod.NAMES.items()}, stop_dist=mod.STOP_DIST,
                   cruise=mod.CRUISE, trk=[mod.TRK_GREETING, mod.TRK_HOW_CAN_I_HELP], auto=list(MON),
                   mon=dict(ok=MON_OK_S, bad=MON_BAD_S))
        resp = Response(PAGE.replace("__CFG__", json.dumps(cfg)), mimetype="text/html")
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.get("/api/console/state")
    def c_state():
        if not dev_ok():
            return no()
        r, now = get_robot(), time.time()
        if r is None:
            return jsonify(ok=False, message="Starting")
        nav = dict(T.nav) if T.nav else None
        if nav:
            nav["elapsed"] = int((nav["ended"] or now) - nav["started"])
        mot = dict(T.motor) if T.motor else None
        if mot:
            mot["left_s"] = round(max(0, mot["end"] - now), 1)
        return jsonify(ok=True, hw=hw(r), auto=T.auto, fault=getattr(r, "fault", None), running=sorted(T.running), motor=mot, motor_result=T.motor_result, nav=nav,
                       markers={str(i): {"distance": round(v["distance"], 2), "offset": round(v["offset"], 2)}
                                for i, v in r.vision.latest().items()},
                       results={k: dict(v, age=int(now - v["t"])) for k, v in T.results.items()})

    @app.post("/api/console/check")
    def c_check():
        if not dev_ok():
            return no()
        ok, msg = start_checks(str((request.get_json(silent=True) or {}).get("id", "")))
        return jsonify(ok=ok, message=msg)

    @app.post("/api/console/motor")
    def c_motor():
        if not dev_ok():
            return no()
        d = request.get_json(silent=True) or {}
        try:
            ok, msg = start_motors(d.get("left"), d.get("right"), d.get("seconds", 2))
        except (TypeError, ValueError):
            ok, msg = False, "Bad motor values"
        return jsonify(ok=ok, message=msg)

    @app.post("/api/console/nav")
    def c_nav():
        if not dev_ok():
            return no()
        try:
            ok, msg = start_nav(int((request.get_json(silent=True) or {}).get("target")))
        except (TypeError, ValueError):
            ok, msg = False, "Enter a marker number"
        return jsonify(ok=ok, message=msg)

    @app.post("/api/console/stop")
    def c_stop():                                       # emergency stop: deliberately NOT behind the passcode
        r = get_robot()
        T.stop.set()
        if r is not None and hw(r):
            r.set_test_mode(True)                       # also stops any real delivery
            r.request_cancel()
            r.esp.stop()
        return jsonify(ok=True, message="Stopped. Test mode is on")

    @app.post("/api/console/auto")
    def c_auto():
        if not dev_ok():
            return no()
        T.auto = bool((request.get_json(silent=True) or {}).get("on"))
        return jsonify(ok=True, message="Auto-check on" if T.auto else "Auto-check paused")

    @app.post("/api/console/send")
    def c_send():
        if not dev_ok():
            return no()
        cmd, r = str((request.get_json(silent=True) or {}).get("cmd", "")).strip().lower(), get_robot()
        if not hw(r):
            return jsonify(ok=False, message="Robot hardware is not running")
        if not SEND_OK.match(cmd):
            return jsonify(ok=False, message="Command not allowed")
        r.esp.send(cmd)
        return jsonify(ok=True, message="Sent: " + cmd)


PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Robot console</title>
<style>
:root{--bg:#f3f5f9;--ink:#0f172a;--mut:#64748b;--line:#e8ecf2;--blue:#2563eb;--green:#15803d;--red:#b91c1c;--amber:#b45309}
*{box-sizing:border-box}[hidden]{display:none!important}
body{margin:0;font:15px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--ink)}
button,input{font:inherit}button{cursor:pointer}
.wrap{max-width:1500px;margin:0 auto;padding:0 clamp(12px,2.5vw,32px)}
.top{position:sticky;top:0;z-index:10;background:#fffffff2;backdrop-filter:blur(6px);border-bottom:1px solid var(--line)}
.top .wrap{height:58px;display:flex;align-items:center;gap:12px}
.row{display:flex;align-items:center;gap:10px;flex-wrap:wrap}.sp{flex:1}.grow{flex:1;min-width:200px}
.card{background:#fff;border-radius:14px;padding:16px;box-shadow:0 1px 3px #0f172a14}
.bar{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin-top:16px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(390px,100%),1fr));gap:16px;margin:16px 0 40px}
.span2{grid-column:span 2}@media(max-width:900px){.span2{grid-column:auto}}
h2{margin:0 0 2px;font-size:1.02rem}.sub,small{color:var(--mut);font-size:.8rem}
.btn{border:0;border-radius:10px;padding:10px 14px;font-weight:700;color:#fff;background:var(--blue);text-decoration:none;display:inline-block}
.btn:disabled{opacity:.45;cursor:not-allowed}.btn.sm{padding:6px 12px;font-size:.84rem}
.btn.outline{background:#fff;color:var(--ink);border:1px solid #cbd5e1}.btn.red{background:var(--red)}.btn.green{background:var(--green)}.btn.grey{background:#e2e8f0;color:#1e293b}
.tag{padding:3px 10px;border-radius:999px;font-size:.72rem;font-weight:700;background:#e2e8f0;color:#334155}
.tag.IDLE{background:#dcfce7;color:#166534}.tag.NAVIGATING,.tag.RETURNING,.tag.ARRIVED{background:#dbeafe;color:#1e40af}
.tag.HELP{background:#fee2e2;color:#b91c1c}.tag.TEST,.tag.CAMERA{background:#fef3c7;color:#92400e}
.pill{padding:4px 10px;border-radius:999px;font-size:.72rem;font-weight:700;background:#e2e8f0}.pill.ok{background:#dcfce7;color:#166534}.pill.bad{background:#fee2e2;color:#991b1b}
.sw{display:flex;align-items:center;gap:8px;font-weight:600;cursor:pointer}.sw input{display:none}
.track{width:44px;height:25px;border-radius:999px;background:#cbd5e1;position:relative;transition:.15s}
.track:after{content:"";position:absolute;top:3px;left:3px;width:19px;height:19px;border-radius:50%;background:#fff;transition:.15s}
.sw input:checked+.track{background:var(--amber)}.sw input:checked+.track:after{left:22px}
input[type=password],input[type=number]{width:100%;padding:10px;border:1px solid #cbd5e1;border-radius:10px;margin-top:10px}
.crow{display:grid;grid-template-columns:24px minmax(130px,1fr) minmax(0,1.5fr) auto;gap:10px;align-items:center;padding:9px 0;border-top:1px solid var(--line)}
.cdet{font:600 .75rem ui-monospace,Menlo,monospace;color:var(--mut);word-break:break-word}
.cdet.pass{color:#166534}.cdet.warn{color:#92400e}.cdet.fail{color:#b91c1c}
.ico{width:22px;height:22px;border-radius:50%;display:inline-flex;align-items:center;justify-content:center;font-size:.75rem;font-weight:800;background:#e2e8f0;color:#64748b}
.ico.pass{background:#dcfce7;color:#166534}.ico.warn{background:#fef3c7;color:#92400e}.ico.fail{background:#fecaca;color:#991b1b}
.ico.run{background:none;border:2px solid #94a3b8;border-top-color:transparent;animation:sp .8s linear infinite}@keyframes sp{to{transform:rotate(360deg)}}
.pad{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin:12px 0}.pad .btn{padding:16px 4px}
input[type=range]{width:100%;margin:6px 0 10px}
.big{font-weight:700;font-size:1.05rem;margin:10px 0 4px}
.note{background:#fef3c7;color:#92400e;border-radius:10px;padding:8px 12px;font-size:.84rem;margin-top:10px}
#cam{width:100%;aspect-ratio:4/3;max-height:72vh;object-fit:contain;background:#0f172a;border-radius:10px;margin-top:10px;display:block}
.chips{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px}.chip{padding:3px 10px;border-radius:999px;font-size:.75rem;font-weight:700;background:#dcfce7;color:#166534}.chip.none{background:#e2e8f0;color:#475569}
.diag{display:grid;grid-template-columns:1fr 1.2fr 1fr;gap:12px 8px;align-items:center;justify-items:center;padding:16px 8px;margin-top:10px;background:#f8fafc;border:1px solid var(--line);border-radius:12px}
.fl{grid-area:1/1}.f{grid-area:1/2}.fr{grid-area:1/3}.l{grid-area:2/1}.rb{grid-area:2/2}.r{grid-area:2/3}.bk{grid-area:3/2}
.p{padding:3px 9px;border-radius:999px;font:600 .72rem ui-monospace,Menlo,monospace;white-space:nowrap}
.p.ok{background:#dcfce7;color:#166534}.p.warn{background:#fef3c7;color:#92400e}.p.bad{background:#fee2e2;color:#991b1b}
.rb{width:70px;height:60px;border:2px solid var(--blue);border-radius:12px;display:flex;align-items:center;justify-content:center;color:var(--blue);font-weight:800;font-size:.75rem}
.abtns{display:flex;gap:6px;flex-wrap:wrap;margin-top:10px}
#toast{position:fixed;left:50%;bottom:24px;transform:translate(-50%,20px);background:#0f172a;color:#fff;padding:10px 18px;border-radius:999px;opacity:0;transition:.2s;z-index:60;pointer-events:none;max-width:90vw}
#toast.show{opacity:1;transform:translate(-50%,0)}
</style></head><body>
<header class="top"><div class="wrap">
 <b style="font-size:1.1rem">🛠️ Robot console</b><span class="tag" id="stateTag">…</span><span class="sp"></span>
 <span class="pill" id="conn">Connecting</span>
 <a class="btn outline sm" href="/">← Restaurant</a>
 <button class="btn outline sm" id="lockBtn" onclick="lock()" hidden>🔓 Lock</button>
</div></header>
<div class="wrap">
<section class="card" id="gate" style="max-width:420px;margin:40px auto">
 <h2>Staff sign in</h2><div class="sub">Enter the passcode to use the robot console.</div>
 <input id="codeIn" type="password" inputmode="numeric" placeholder="Passcode" autocomplete="off" onkeydown="if(event.key==='Enter')unlock()">
 <button class="btn" style="width:100%;margin-top:10px" onclick="unlock()">Unlock</button>
</section>
<div id="app" hidden>
 <section class="card bar">
  <div class="grow"><b id="msg">…</b><div class="sub" id="alertTxt"></div></div>
  <label class="sw"><span>Test mode</span><input type="checkbox" id="testSwitch" onchange="toggleTest(this)"><span class="track"></span></label>
  <button class="btn grey sm" onclick="resetBoot()">Retry boot / operator reset</button>
  <button class="btn red" onclick="stopAll()" title="Stops the motors and switches test mode on">⛔ STOP ALL</button>
 </section>
 <div class="grid">
  <section class="card span2">
   <div class="row"><div class="grow"><h2>System checks</h2><div class="sub" id="monInfo"></div></div>
    <label class="sw"><span>Auto-check</span><input type="checkbox" id="autoSw" checked onchange="toggleAuto(this)"><span class="track"></span></label>
    <button class="btn sm" onclick="runCheck('all')">Run all checks</button></div>
   <div id="checks" style="margin-top:8px"></div>
  </section>

  <section class="card">
   <h2>Motor test</h2><div class="sub">Checks that each motor turns and the ESP32 receives the command.</div>
   <div class="note" id="tmHint">Test mode is off. Switch it on (top bar) to enable the motors. <b>Lift the wheels off the ground first.</b></div>
   <div class="pad" id="pad"></div>
   <div class="sub">Left / Right = that motor only. Spin = turn on the spot. ▲ forward, ▼ backward.</div>
   <div class="row" style="margin-top:8px"><small>Speed</small><b id="spv">160</b><small>of 255</small></div>
   <input type="range" id="sp" min="80" max="255" value="160" oninput="sp=+this.value;$('spv').textContent=sp">
   <div class="row"><small>Run for</small><b id="durv">2</b><small>seconds</small></div>
   <input type="range" id="dur" min="0.5" max="5" step="0.5" value="2" oninput="dur=+this.value;$('durv').textContent=dur">
   <div class="big" id="motorLine"></div><div class="sub" id="motorRes"></div>
  </section>

  <section class="card">
   <h2>Marker debug and navigation test</h2><div class="sub">Kitchen = 0, tables = 1 to <span id="maxT"></span>.</div>
   <input type="number" id="mk" min="0" step="1" value="1" oninput="paintMarker()">
   <div class="big" id="mkLive"></div><div class="sub" id="mkSub"></div>
   <div class="row" style="margin-top:10px">
    <button class="btn green" id="goBtn" onclick="goNav()">🤖 Go to this marker</button>
    <button class="btn red sm" onclick="stopAll()">Stop</button></div>
   <div class="big" id="navLine"></div><div class="sub" id="navRes"></div>
   <div class="note">The robot will <b>move</b>: it spins to search, drives towards the marker and stops about <span id="sd"></span> m away. Needs Test mode on. Keep the floor clear. It only sees obstacles with working ultrasonic sensors.</div>
  </section>

  <section class="card span2">
   <div class="between row"><div class="grow"><h2>Camera view</h2></div><button class="btn grey sm" id="camBtn" onclick="toggleCam()">Hide</button></div>
   <img id="cam" alt="camera view"><div class="chips" id="chips"></div>
   <div class="sub" style="margin-top:6px">Green outline = detected marker &middot; Red = square shape that did not decode &middot; Yellow line = straight ahead</div>
  </section>

  <section class="card">
   <h2>Live sensors</h2>
   <div class="diag"><span class="p fl" id="p_front_left"></span><span class="p f" id="p_front"></span><span class="p fr" id="p_front_right"></span>
    <span class="p l" id="p_left"></span><div class="rb">ROBOT</div><span class="p r" id="p_right"></span><span class="p bk" id="p_back"></span></div>
   <div class="sub" style="margin-top:6px">Green = clear &middot; Amber = close &middot; Red = blocked or no echo.</div>
   <div class="sub" id="keyline" style="margin-top:6px"></div>
  </section>

  <section class="card">
   <h2>Audio</h2><div class="sub">Play any voice line from the DFPlayer.</div><div class="abtns" id="audio"></div>
  </section>
 </div>
</div>
</div>
<div id="toast"></div>
<script>
const CFG=__CFG__;
const $=id=>document.getElementById(id);
function h(t,c,x){const e=document.createElement(t);if(c)e.className=c;if(x!==undefined)e.textContent=x;return e;}
let code=sessionStorage.getItem('devcode')||'',rows={},camOn=true,toastT=null,sp=160,dur=2,lastS={},lastC={};
function toast(m){const t=$('toast');t.textContent=m||'';t.className=m?'show':'';clearTimeout(toastT);if(m)toastT=setTimeout(()=>{t.className='';},3500);}
async function api(url,body){
 const o=body===undefined?{headers:{'X-Dev-Code':code}}:{method:'POST',headers:{'Content-Type':'application/json','X-Dev-Code':code},body:JSON.stringify(body)};
 const r=await fetch(url,o),j=await r.json().catch(()=>({ok:false,message:'Bad reply'}));
 if(r.status===403&&code)lock();return j;}
function show(){const on=!!code;$('gate').hidden=on;$('app').hidden=!on;$('lockBtn').hidden=!on;
 const img=$('cam');if(on&&camOn){if(!img.getAttribute('src'))img.src='/video?code='+encodeURIComponent(code)+'&t='+Date.now();}else img.removeAttribute('src');}
function lock(){code='';sessionStorage.removeItem('devcode');show();}
async function unlock(){
 const c=$('codeIn').value,r=await fetch('/api/unlock',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({code:c})});
 if(r.ok){code=c;sessionStorage.setItem('devcode',c);$('codeIn').value='';show();tick();}else toast('Wrong passcode');}
function toggleCam(){camOn=!camOn;$('camBtn').textContent=camOn?'Hide':'Show';show();}
async function toggleTest(el){toast((await api('/api/testmode',{on:el.checked})).message);tick();}
async function resetBoot(){toast((await api('/api/reset',{})).message);}
async function toggleAuto(el){toast((await api('/api/console/auto',{on:el.checked})).message);tick();}
async function stopAll(){toast((await api('/api/console/stop',{})).message);tick();}

/* checks */
function buildChecks(){const box=$('checks');box.replaceChildren();
 CFG.checks.forEach(c=>{const r=h('div','crow'),ico=h('span','ico','–'),nm=h('div'),det=h('div','cdet','Not run'),b=h('button','btn outline sm','Run');
  nm.append(h('b','',c.label),h('br'),h('small','',c.hint+(CFG.auto.includes(c.id)?'':' · manual only')));b.onclick=()=>runCheck(c.id);r.append(ico,nm,det,b);box.appendChild(r);rows[c.id]={ico,det,b};});}
async function runCheck(id){const j=await api('/api/console/check',{id:id});toast(j.message);tick();}
function paintChecks(C){CFG.checks.forEach(k=>{const R=rows[k.id],res=C.results[k.id];
 if(C.running.includes(k.id)){R.ico.className='ico run';R.ico.textContent='';R.det.className='cdet';R.det.textContent=k.id==='keypad'?'Press any key on the keypad...':'Running...';R.b.disabled=true;return;}
 R.b.disabled=false;
 if(!res){R.ico.className='ico';R.ico.textContent='–';R.det.className='cdet';R.det.textContent='Not run';return;}
 R.ico.className='ico '+res.level;R.ico.textContent=res.level==='pass'?'✓':(res.level==='warn'?'!':'✕');
 R.det.className='cdet '+res.level;R.det.textContent=res.detail+'  ('+res.age+' s ago'+(res.auto?', auto':'')+(res.fails>1?', failed '+res.fails+'x in a row':'')+')';});}

/* motors */
function buildMotor(){const pad=$('pad');
 [['Left ▲',1,0],['Both ▲',1,1],['Right ▲',0,1],['Spin ⟲',-1,1],null,['Spin ⟳',1,-1],['Left ▼',-1,0],['Both ▼',-1,-1],['Right ▼',0,-1]].forEach(p=>{
  if(!p){const b=h('button','btn red','STOP');b.onclick=stopAll;pad.appendChild(b);return;}
  const b=h('button','btn',p[0]);b.dataset.mv='1';b.onclick=()=>motor(p[1]*sp,p[2]*sp);pad.appendChild(b);});}
async function motor(l,r){const j=await api('/api/console/motor',{left:l,right:r,seconds:dur});toast(j.message);tick();}

/* markers and navigation */
const NR={ok:'Reached the marker',lost:'Could not find it after searching all the way round',blocked:'Path blocked for too long',cancelled:'Stopped'};
const mkNum=()=>{const v=$('mk').value;return v===''?-1:+v;};
const mkName=n=>CFG.names[n]||('Marker '+n);
function paintMarker(){const n=mkNum(),m=(lastC.markers||{})[n];
 $('mkLive').textContent=mkName(n)+': '+(m?'✅ seen, '+m.distance.toFixed(2)+' m':'not in view');
 $('mkSub').textContent=m?('Position '+(Math.abs(m.offset)<0.1?'centred':(m.offset<0?'left of centre ':'right of centre '))+m.offset.toFixed(2)+' (-1 left, +1 right)'):'Point the camera at it, or press Go and the robot will search.';}
async function goNav(){const j=await api('/api/console/nav',{target:mkNum()});toast(j.message);tick();}

/* audio */
function buildAudio(){const box=$('audio');
 [['Greeting','t'+CFG.trk[0]],['How can I help','t'+CFG.trk[1]],['Table 1','table 1'],['Table 2','table 2'],['Table 3','table 3'],['Table 4','table 4'],['Table 5','table 5'],
  ['Arrived','arrived'],['Excuse me','excuse'],['Lost','lost'],['Returning','returning'],['Coming','coming'],['Low battery','lowbat'],['Vol −','-'],['Vol +','+'],['Stop audio','stopaudio']].forEach(a=>{
  const b=h('button','btn outline sm',a[0]);b.onclick=async()=>toast((await api('/api/console/send',{cmd:a[1]})).message);box.appendChild(b);});}

/* paint everything */
function paint(S,C){lastS=S;lastC=C;
 const t=$('stateTag');t.textContent=S.state;t.className='tag '+S.state.split(' ')[0];
 $('msg').textContent=S.msg||'';$('alertTxt').textContent=S.alert||'';$('testSwitch').checked=!!S.test_mode;
 paintChecks(C);$('autoSw').checked=!!C.auto;
 const tm=!!S.test_mode,busy=!!(C.motor||(C.nav&&!C.nav.ended));
 document.querySelectorAll('#pad [data-mv]').forEach(b=>b.disabled=!tm||busy);
 $('goBtn').disabled=!tm||busy;$('tmHint').hidden=tm;
 $('motorLine').textContent=C.motor?('Running: left '+C.motor.left+', right '+C.motor.right+' · '+C.motor.left_s+' s left'):'';
 $('motorRes').textContent=C.motor?'':(C.motor_result||'');
 paintMarker();
 const n=C.nav;
 $('navLine').textContent=!n?'':(n.ended?('Marker '+n.target+': '+(NR[n.result]||n.result)+(n.dist?' (stopped '+n.dist+' m away)':'')):('Running... '+(S.msg||'')));
 $('navRes').textContent=n?('Run time '+n.elapsed+' s'):'';
 const ch=$('chips');ch.replaceChildren();
 const ids=Object.keys(C.markers);if(ids.length)ids.forEach(i=>ch.appendChild(h('span','chip',mkName(i)+' ('+C.markers[i].distance.toFixed(2)+' m)')));else ch.appendChild(h('span','chip none','No markers'));
 const ss=S.sensors||{},th=S.thresholds||{stop:30,clear:60},cls={front_left:'fl',front:'f',front_right:'fr',left:'l',right:'r',back:'bk'};
 Object.keys(cls).forEach(k=>{const el=$('p_'+k),v=ss[k];let c,x;
  if(v===null||v===undefined){c='bad';x='No echo';}else{x=v+' cm';c=v<th.stop?'bad':(v<th.clear?'warn':'ok');}
  el.className='p '+cls[k]+' '+c;el.textContent=x;});
 $('keyline').textContent='Last keypad key: '+(S.last_key||'none');}
async function tick(){
 if(!code)return;
 try{
  const [S,C]=await Promise.all([fetch('/api/status').then(r=>r.json()),api('/api/console/state')]);
  $('conn').className='pill ok';$('conn').textContent='Online';
  if(C.ok)paint(S,C);
 }catch(e){$('conn').className='pill bad';$('conn').textContent='Robot offline';}}
$('maxT').textContent=Math.max(...CFG.tables);$('monInfo').textContent='Checks repeat by themselves every '+CFG.mon.ok+' s (failing ones every '+CFG.mon.bad+' s). If something critical fails, the robot stops, and it restarts by itself when the hardware answers again.';$('sd').textContent=CFG.stop_dist;
buildChecks();buildMotor();buildAudio();show();tick();setInterval(tick,1000);
</script></body></html>"""
