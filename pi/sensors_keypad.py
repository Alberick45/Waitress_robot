from gpiozero import DigitalOutputDevice, DigitalInputDevice
import time

# ---- Ultrasonic sensors: (TRIG, ECHO) ----
SENSOR_PINS = [(4, 17), (27, 22), (5, 6), (13, 19), (26, 12), (16, 20)]
sensors = [(DigitalOutputDevice(t), DigitalInputDevice(e)) for t, e in SENSOR_PINS]

def read_cm(trig, echo, timeout=0.03):
    trig.on(); time.sleep(0.00001); trig.off()
    t0 = time.monotonic()
    while not echo.value:                      # wait for echo to go high
        if time.monotonic() - t0 > timeout: return None
    start = time.monotonic()
    while echo.value:                          # wait for echo to go low
        if time.monotonic() - start > timeout: return None
    return (time.monotonic() - start) * 34300 / 2

# ---- Keypad ----
ROW_PINS = [23, 24, 25, 8]
COL_PINS = [18, 21, 7, 9]
KEYS = [["1", "2", "3", "A"],
        ["4", "5", "6", "B"],
        ["7", "8", "9", "C"],
        ["*", "0", "#", "D"]]

rows = [DigitalOutputDevice(p, initial_value=True) for p in ROW_PINS]
cols = [DigitalInputDevice(p, pull_up=True) for p in COL_PINS]

def read_key():
    for r, row in enumerate(rows):
        row.off()                              # drive this row low
        for c, col in enumerate(cols):
            if col.is_active:                  # pulled low = pressed
                row.on()
                return KEYS[r][c]
        row.on()
    return None

# ---- Main loop ----
last_key = None
try:
    while True:
        # Read sensors one at a time so they don't hear each other's pings
        dists = []
        for trig, echo in sensors:
            d = read_cm(trig, echo)
            dists.append(round(d, 1) if d else None)
            time.sleep(0.06)
        print("Distances (cm):", dists)

        key = read_key()
        if key and key != last_key:
            print("Key pressed:", key)
        last_key = key
except KeyboardInterrupt:
    pass