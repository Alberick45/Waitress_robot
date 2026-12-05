import serial, time

def crc8(d):
    c = 0
    for b in d:
        c ^= b
        for _ in range(8):
            c = ((c << 1) ^ 7) & 255 if c & 128 else (c << 1) & 255
    return c

s = serial.Serial("/dev/serial0", 115200, timeout=0.3)
s.reset_input_buffer()

def tx(cmd):
    d = cmd.encode()
    s.write(b"\n" + d + b"*%02X\n" % crc8(d))

def rx(t=1.2):
    out, end = [], time.time() + t
    while time.time() < end:
        l = s.readline().decode(errors="ignore").strip()
        if l:
            out.append(l)
    return out

print("listening 2s for boot/heartbeat lines:", rx(2))
for cmd in ["ping", "status", "ping", "d"]:
    tx(cmd)
    print(f"{cmd!r:10} ->", rx())
s.write(b"ping\n")
print("plain 'ping' (v1.2 should ignore it):", rx())
s.write(b"\nping*00\n")
print("wrong checksum (v1.2 should answer err crc):", rx())
# noise burst then a good command
s.write(bytes([0xFF, 0x00, 0x55, 0xAA]) * 3)
tx("ping")
print("after line noise, ping ->", rx())
