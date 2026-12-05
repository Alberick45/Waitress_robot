#!/usr/bin/env python3
"""
ULTRASONIC TEST - only the HC-SR04 sensors, nothing else.
Stop waitress_pi.py first (it uses the same GPIO pins).

  python3 ultrasonic_test.py                 scan all six sensors in turn
  python3 ultrasonic_test.py front           one sensor, with statistics
  python3 ultrasonic_test.py --pins 4 17     any TRIG ECHO pair (BCM numbers)
  python3 ultrasonic_test.py front --swap    same, but with TRIG and ECHO swapped
Ctrl+C stops and prints a summary.
"""
import sys
import time

from gpiozero import DigitalInputDevice, DigitalOutputDevice

# name: (TRIG BCM, ECHO BCM)     physical pins in brackets
SENSORS = {
    "front":       (4, 17),    # [7]  [11]
    "front_left":  (27, 22),   # [13] [15]
    "front_right": (5, 6),     # [29] [31]
    "left":        (13, 19),   # [33] [35]
    "right":       (26, 12),   # [37] [32]
    "back":        (16, 20),   # [36] [38]
}

HINTS = {
    "idle_high": "ECHO is already HIGH before any trigger. It is touching 3.3 V or 5 V, the divider's bottom "
                 "resistor is not reaching GND, or this GPIO is wired to the wrong sensor pin. Fix this first.",
    "no_echo":   "No pulse came back after the trigger. Check in order: (1) sensor VCC measures about 5 V with a "
                 "multimeter and its GND is joined to the Pi GND, (2) TRIG and ECHO are not swapped (try --swap), "
                 "(3) the wires are on these BCM numbers, not physical pin numbers, (4) the ECHO divider's top "
                 "resistor really joins the sensor's ECHO pin to the GPIO.",
    "never_ends": "ECHO went high and never came back down. The divider is missing its resistor to GND, or the "
                  "sensor is faulty.",
}


def probe(trig, echo, timeout=0.03):
    """Fire one ping. Returns (status, cm, pulse_us). status: ok | idle_high | no_echo | never_ends"""
    if echo.value:
        return "idle_high", None, None
    trig.on()
    time.sleep(0.00002)
    trig.off()
    t0 = time.perf_counter()
    while not echo.value:
        if time.perf_counter() - t0 > timeout:
            return "no_echo", None, None
    start = time.perf_counter()
    while echo.value:
        if time.perf_counter() - start > timeout:
            return "never_ends", None, None
    width = time.perf_counter() - start
    return "ok", width * 34300 / 2, width * 1e6


def parse_args():
    args = sys.argv[1:]
    if "--pins" in args:
        i = args.index("--pins")
        sel = {"custom": (int(args[i + 1]), int(args[i + 2]))}
    elif args and args[0] in SENSORS:
        sel = {args[0]: SENSORS[args[0]]}
    else:
        sel = dict(SENSORS)
    if "--swap" in args:
        sel = {n: (e, t) for n, (t, e) in sel.items()}
        print("NOTE: TRIG and ECHO swapped for this test.")
    return sel


def main():
    sel = parse_args()
    devs = {n: (DigitalOutputDevice(t), DigitalInputDevice(e)) for n, (t, e) in sel.items()}
    stats = {n: {"ok": 0, "total": 0, "min": 9999.0, "max": 0.0} for n in sel}

    print("ECHO idle level (should be 0 for every sensor):")
    for n, (_, echo) in devs.items():
        print(f"  {n:12s} GPIO{sel[n][1]:<3d} -> {int(echo.value)}" + ("   <-- BAD" if echo.value else ""))
    print("Move your hand 10 to 50 cm in front of the sensor(s).\n")

    single = len(sel) == 1
    hinted = set()
    count = 0
    try:
        while True:
            count += 1
            parts = []
            for n, (trig, echo) in devs.items():
                status, cm, us = probe(trig, echo)
                st = stats[n]
                st["total"] += 1
                if status == "ok":
                    st["ok"] += 1
                    st["min"], st["max"] = min(st["min"], cm), max(st["max"], cm)
                    parts.append(f"{n}: {cm:6.1f} cm")
                    if single:
                        print(f"#{count:<4d} ok   {cm:6.1f} cm   (pulse {us:.0f} us)")
                else:
                    parts.append(f"{n}: {status}")
                    if single:
                        print(f"#{count:<4d} {status}")
                    if (n, status) not in hinted:
                        hinted.add((n, status))
                        print(f"   [{n}] {HINTS[status]}")
                time.sleep(0.06)           # let echoes die away before the next sensor fires
            if not single:
                print(" | ".join(parts))
            time.sleep(0.15)
    except KeyboardInterrupt:
        print("\n---- SUMMARY ----")
        for n, st in stats.items():
            if st["ok"]:
                print(f"{n:12s} {st['ok']}/{st['total']} good readings, {st['min']:.1f} to {st['max']:.1f} cm")
            else:
                print(f"{n:12s} {st['ok']}/{st['total']} good readings  <-- NOT WORKING")


if __name__ == "__main__":
    main()
