import serial, time
s = serial.Serial("/dev/serial0", 115200, timeout=0.2)
s.reset_input_buffer()
raw, t = b"", time.time()
while time.time() - t < 14:
    raw += s.read(256)
print("bytes received from ESP32:", len(raw))
print(repr(raw[:200]))
