"""Type commands to the ESP32 (firmware v1.2+). Checksums are added and checked for you.
   Examples:  ping    t3    table 2    m 120 120    s     Ctrl+C to quit.
   Set CRC = False for old v1.1 firmware."""
import serial, threading

CRC = True
ser = serial.Serial("/dev/serial0", 115200, timeout=1)
ser.reset_input_buffer()


def crc8(data: bytes) -> int:
    c = 0
    for b in data:
        c ^= b
        for _ in range(8):
            c = ((c << 1) ^ 0x07) & 0xFF if c & 0x80 else (c << 1) & 0xFF
    return c


def reader():
    while True:
        line = ser.readline().decode(errors="ignore").strip()
        if not line:
            continue
        if not CRC:
            print(f"\nFrom ESP: {line}")
            continue
        body, _, tail = line.rpartition("*")
        try:
            good = len(tail) == 2 and crc8(body.encode()) == int(tail, 16)
        except ValueError:
            good = False
        print(f"\nFrom ESP: {body}" if good else f"\nFrom ESP (BAD CHECKSUM, ignored): {line!r}")


threading.Thread(target=reader, daemon=True).start()

print("Pi ready. Type a message and press Enter (Ctrl+C to quit).")
try:
    while True:
        msg = input("> ")
        if msg:
            data = msg.encode()
            if CRC:
                data += b"*%02X" % crc8(data)
            ser.write(b"\n" + data + b"\n")
except KeyboardInterrupt:
    pass
