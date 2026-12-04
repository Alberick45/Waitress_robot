#include <Arduino.h>

static uint8_t crc8(const char* s, size_t n) {
  uint8_t c = 0;
  for (size_t i = 0; i < n; i++) {
    c ^= (uint8_t)s[i];
    for (int k = 0; k < 8; k++) c = (c & 0x80) ? (uint8_t)((c << 1) ^ 0x07) : (uint8_t)(c << 1);
  }
  return c;
}

static void sendLine(const char* text) {
  Serial.printf("\n%s*%02X\n", text, crc8(text, strlen(text)));
}

static void handle(char* line) {
  char* star = strrchr(line, '*');
  // No "*HH" tail = plain text (someone typing in a monitor): ignore, never reply as if it were the Pi
  if (!star || strlen(star + 1) != 2 || !isxdigit(star[1]) || !isxdigit(star[2])) return;
  uint8_t got = (uint8_t)strtoul(star + 1, nullptr, 16);
  *star = 0;
  if (crc8(line, strlen(line)) != got) { sendLine("err crc"); return; }

  if (!strcmp(line, "ping"))               sendLine("ok pong");
  else if (!strncmp(line, "debug ", 6))    sendLine("ok debug");        // set your debug flag here
  else if (!strcmp(line, "status"))        sendLine("ok status audio=1"); // report the real DFPlayer state
  else                                     sendLine("err cmd");
}

static char buf[96];
static size_t len = 0;

void setup() { Serial.begin(115200); }

void loop() {
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n' || c == '\r') {
      if (len) { buf[len] = 0; handle(buf); len = 0; }
    } else if (c >= 32 && c < 127) {            // drop noise bytes
      if (len < sizeof(buf) - 1) buf[len++] = c; else len = 0;
    }
  }
}