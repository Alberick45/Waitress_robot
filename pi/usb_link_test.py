#!/usr/bin/env python3
"""USB link test: Raspberry Pi <-> ESP32 over the USB cable ONLY. Needs firmware v1.4+.
Nothing else is started (no camera, sensors or motors) and NO motor commands are ever sent.

  python3 usb_link_test.py                 auto-find /dev/ttyUSB* or /dev/ttyACM*
  python3 usb_link_test.py /dev/ttyUSB0    use a specific port
  python3 usb_link_test.py --count 200     more pings for the reliability test (default 100)

Checksums: every line is  text*HH  (CRC-8, poly 0x07, init 0). Same as waitress2.py / the firmware.
"""
import glob
import statistics
import sys
import time

import serial

BAUD = 115200


def crc8(data: bytes) -> int:
    c = 0
    for b in data:
        c ^= b
        for _ in range(8):
            c = ((c << 1) ^ 0x07) & 0xFF if c & 0x80 else (c << 1) & 0xFF
    return c


def find_port():
    ports = sorted(glob.glob("/dev/ttyUSB*") + glob.glob("/dev/ttyACM*"))
    return ports[0] if ports else None


def open_port(path):
    s = serial.Serial()
    s.port, s.baudrate, s.timeout = path, BAUD, 0.2
    # Do NOT touch dtr/rts. Linux raises both together on open, which leaves the ESP32 auto-reset circuit
    # idle. Setting them False one after the other passes through a state that pulses the ESP32's reset line.
    s.open()
    return s


def tx(s, cmd):
    d = cmd.encode()
    s.write(b"\n" + d + b"*%02X\n" % crc8(d))


def unframe(line):
    """Return text if the line has a valid checksum, else None."""
    body, star, tail = line.rpartition("*")
    if star and len(tail) == 2:
        try:
            if crc8(body.encode()) == int(tail, 16):
                return body
        except ValueError:
            pass
    return None


def rx(s, wait=1.0):
    """Collect lines for `wait` seconds -> (valid_texts, bad_or_plain_lines)."""
    good, other, end = [], [], time.time() + wait
    while time.time() < end:
        raw = s.readline()
        if not raw:
            continue
        line = raw.decode(errors="ignore").strip()
        if not line:
            continue
        t = unframe(line)
        (good if t is not None else other).append(t if t is not None else line)
    return good, other


def ask(s, cmd, wait=1.0):
    s.reset_input_buffer()
    tx(s, cmd)
    return rx(s, wait)


results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  - {detail}" if detail else ""))


def main():
    args = [a for a in sys.argv[1:]]
    count = 100
    if "--count" in args:
        i = args.index("--count")
        count = int(args[i + 1])
        del args[i:i + 2]
    path = args[0] if args else find_port()

    print("USB link test (Pi <-> ESP32 over the USB cable)")
    print("-" * 56)
    if not path:
        print("No /dev/ttyUSB* or /dev/ttyACM* found.")
        print("  - Is the ESP32 plugged into the Pi's DATA micro-USB port (the inner one) through an OTG adapter?")
        print("  - Is the cable a data cable? Charge-only cables show nothing.")
        print("  - Check with:  lsusb   and   dmesg | tail -20")
        sys.exit(1)
    print(f"Port: {path} at {BAUD} baud")
    try:
        s = open_port(path)
    except (serial.SerialException, OSError) as e:
        print(f"Could not open {path}: {e}")
        print("  - Is another program using it (waitress2.py, Arduino monitor, screen)?")
        sys.exit(1)

    time.sleep(1.5)                               # let the ESP32 finish any boot caused by plugging in
    s.reset_input_buffer()

    print("\n1. Basic conversation")
    # The ESP32 spends up to ~16 s in its start-up self-test (DFPlayer retries) and ignores commands meanwhile.
    print("  waiting for the ESP32 to finish starting up (up to 30 s)...")
    good, other, t_end = [], [], time.time() + 30
    while time.time() < t_end:
        good, other = ask(s, "ping", 1.0)
        if any(g.startswith("ok pong") for g in good):
            break
    check("ping -> ok pong", any(g.startswith("ok pong") for g in good), f"got {good or other or 'nothing'}")
    if not good:
        print("\n  No valid reply. If you see plain text lines above, the ESP32 is on old firmware"
              " (needs v1.4: flash robot_waitress_v2).")
        if other:
            print("  Unframed lines heard:", other[:3])
        s.close()
        sys.exit(2)

    good, _ = ask(s, "debug 0")
    check("debug 0 accepted", any(g.startswith("ok") for g in good), str(good))
    good, _ = ask(s, "status", 1.5)
    st = next((g for g in good if g.startswith("ok status")), "")
    check("status reply", bool(st), st)
    if st:
        print("        audio=1 means the DFPlayer works; audio=0 is a DFPlayer wiring/SD problem, not this link.")

    print("\n2. Corruption handling")
    s.reset_input_buffer()
    s.write(b"\nping*00\n")
    good, _ = rx(s, 1.0)
    check("wrong checksum -> err crc", "err crc" in good, str(good))
    s.reset_input_buffer()
    s.write(b"ping\n")
    good, other = rx(s, 1.0)
    check("line with no checksum is not treated as the Pi (no framed reply)",
          not any(g.startswith("ok") for g in good), str(good or "plain-text reply only (a person at the monitor)"))
    s.reset_input_buffer()
    s.write(bytes([0xFF, 0x00, 0x55, 0xAA]) * 3)
    tx(s, "ping")
    good, _ = rx(s, 1.0)
    check("ping still works after line noise", any(g.startswith("ok pong") for g in good), str(good))

    print(f"\n3. Reliability: {count} pings")
    ok, times, bad = 0, [], 0
    for _ in range(count):
        s.reset_input_buffer()
        t0 = time.time()
        tx(s, "ping")
        got = False
        while time.time() - t0 < 0.5:
            raw = s.readline().decode(errors="ignore").strip()
            if not raw:
                continue
            t = unframe(raw)
            if t is None:
                bad += 1
            elif t.startswith("ok pong"):
                got = True
                break
        if got:
            ok += 1
            times.append((time.time() - t0) * 1000)
    check(f"{ok}/{count} pings answered", ok == count, f"{count - ok} lost, {bad} corrupted lines")
    if times:
        print(f"        round trip: avg {statistics.mean(times):.1f} ms, worst {max(times):.1f} ms")

    print("\n4. Does it survive the port being re-opened?")
    s.close()
    time.sleep(0.5)
    s = open_port(path)
    time.sleep(0.3)
    good, _ = ask(s, "ping")
    check("answers after close/re-open (no unwanted reset)", any(g.startswith("ok pong") for g in good), str(good))
    s.close()

    print("\n" + "-" * 56)
    print("RESULT:", "ALL PASSED - USB link is good." if all(results)
          else f"{results.count(False)} check(s) FAILED - see above.")
    sys.exit(0 if all(results) else 3)


if __name__ == "__main__":
    main()
