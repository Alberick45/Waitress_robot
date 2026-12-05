import serial, time
ser = serial.Serial("/dev/serial0", 115200, timeout=1)
ser.reset_input_buffer()
bad = 0
N = 500
for i in range(N):
    msg = f"test{i:04d}"
    ser.write((msg + "\n").encode())
    got = ser.readline().decode(errors="ignore").strip()
    if got != msg:
        bad += 1
        print("MISMATCH:", repr(msg), "->", repr(got))
    time.sleep(0.02)
print(f"{bad}/{N} bad")
