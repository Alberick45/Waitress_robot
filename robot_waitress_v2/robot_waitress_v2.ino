// ====================================================================
//  WAITRESS ROBOT - ACTUATOR FIRMWARE            v1.5  (BTS7960 x2 four-wheel drive + USB link to the Pi + CRC-8 + soft-start)
//  ESP32 + 2x BTS7960 (left pair / right pair) + DFPlayer Mini
//
//  Role : pure ACTUATOR. Powers on, self-checks, then waits for
//         commands from the Raspberry Pi (UART1 or USB cable) or the Serial Monitor.
//         All decisions (vision, navigation) live on the Pi.
//
//  v1.5 : motor section rewritten for two BTS7960 modules (four wheels).
//         Everything else (CRC link, USB link, ramping, watchdog, audio) is unchanged from v1.4.
//
//  Built by  : Albert "PK" Baiden-Amissah
//  Brand     : A3PK Labs  -  "Build. Break. Learn. Repeat."
// ====================================================================

#include <Arduino.h>
#include <stdarg.h>
#include <HardwareSerial.h>
#include <DFRobotDFPlayerMini.h>

// --------------------------------------------------------------------
// TYPES - these MUST stay at the top. The Arduino IDE auto-creates
// function prototypes above your code, and they need these types first.
// (This is what fixed the "'LineReader' has not been declared" error.)
// --------------------------------------------------------------------
struct LineReader {
  char    buf[48];
  uint8_t n = 0;
  bool    dirty = false;      // saw non-printable bytes (line noise)
  bool    overflow = false;   // line was too long
};

enum Motion { M_IDLE, M_TIMED, M_DRIVE };

#define FW_NAME     "Waitress Actuator"
#define FW_VERSION  "1.5"

// ======================= SETTINGS =======================
// ---- debug ----
bool debugOn = true;                        // runtime toggle: "debug 0" / "debug 1"
const unsigned long HEARTBEAT_MS = 10000;   // periodic "alive" line when debugOn

// ---- BTS7960 x2 motor drivers (left pair on one module, right pair on the other) ----
const int L_RPWM = 25;  // left module,  forward PWM
const int L_LPWM = 26;  // left module,  reverse PWM
const int R_RPWM = 21;  // right module, forward PWM
const int R_LPWM = 22;  // right module, reverse PWM
const int EN_PIN = 27;  // joined to R_EN + L_EN of BOTH modules

const int PWM_FREQ = 5000;
const int PWM_RES  = 8;                     // 0..255
const int MAX_DUTY = 255;
const int CRUISE   = 180;                   // normal driving speed
const int TURN     = 160;                   // spin speed
const unsigned long WATCHDOG_MS = 600;      // raw drive stops if no command this long
const bool MOTOR_PULSE_TEST = false;        // true = twitch motors briefly at boot

// ---- DFPlayer (UART2) ----
const bool AUDIO_ENABLED = false;           // false = skip the DFPlayer entirely (no 15 s boot retries)
const int DF_RX = 16;                      // ESP RX  <- DFPlayer TX
const int DF_TX = 17;                       // ESP TX  -> 1k resistor -> DFPlayer RX
const int VOL_DEFAULT = 26;                 // 0..30
const int AUDIO_RETRIES = 5;
const int EXPECTED_TRACKS = 25;             // self-check warns if the SD has fewer
const int BOOT_CHIME_TRACK = 0;             // 0 = silent boot, or a track number

// ---- Raspberry Pi link (UART1) ----
const int PI_RX = 18;                       // ESP RX <- Pi TX
const int PI_TX = 19;                       // ESP TX -> Pi RX
const long PI_BAUD = 115200;
// Every line to/from the Pi ends in "*HH", HH = CRC-8 (poly 0x07, init 0) of the text before the '*'.
//   example:  "ping*DC"   "ok pong*A1"
// true  = lines from the Pi WITHOUT a valid checksum are rejected (safe, recommended)
// false = unframed lines are still accepted (only for debugging with a plain serial terminal)
// The USB Serial Monitor never needs a checksum.
const bool PI_REQUIRE_CRC = true;

// ---- Pi over the USB cable ----
// The USB port works two ways at once, no setting needed:
//   a line WITHOUT a checksum  = a person typing in the Serial Monitor (replies are plain text, as before)
//   a line WITH a valid *HH    = the Pi. From then on (until reset) this firmware answers the Pi in
//                                framed lines and stops printing log/debug text on USB, so the link stays clean.
// The UART wires (GPIO18/19) keep working too, so either link can be used.
bool usbIsPi = false;        // true after the first valid checksummed line arrives on USB
bool replyFramed = false;    // the command being handled came framed (reply framed, not plain text)

// Audio track numbers = SD file names (0001.mp3 ...)
enum Track {
  TRK_TABLE_BASE  = 14,   // table n -> 14 + n  (0015 = table 1 ... 0019 = table 5)
  TRK_ARRIVED     = 20,
  TRK_EXCUSE_ME   = 21,
  TRK_LOST        = 22,
  TRK_RETURNING   = 23,
  TRK_COMING      = 24,
  TRK_LOW_BATTERY = 25
};

// ======================= GLOBALS =======================
HardwareSerial piSerial(1);
HardwareSerial dfSerial(2);
DFRobotDFPlayerMini player;

Stream* replyTo = &Serial;       // where replies go (whoever sent the command)

int  vol       = VOL_DEFAULT;
bool audioOK   = false;
int  fileCount = -1;

Motion motion = M_IDLE;
unsigned long moveEnd = 0;
unsigned long lastDriveCmd = 0;
int curL = 0, curR = 0;

unsigned long noiseLines = 0;    // garbage lines dropped (floating Pi RX pin etc.)
unsigned long crcErrors  = 0;    // Pi lines rejected: bad or missing checksum
bool piSeen = false;             // true after the first valid Pi command
unsigned long lastHeartbeat = 0;

LineReader serialLR, piLR;

// ======================= MESSAGE HELPERS =======================
// All USB monitor lines look like:  [  time ms] [ TAG ] message
static void logLine(const char* tag, const char* fmt, va_list a) {
  if (usbIsPi) return;                                   // keep the USB cable clean for the Pi
  char buf[200];
  vsnprintf(buf, sizeof(buf), fmt, a);
  Serial.printf("[%8lu] [%s] %s\n", millis(), tag, buf);
}
void logInfo(const char* fmt, ...)  { va_list a; va_start(a, fmt); logLine(" INFO", fmt, a); va_end(a); }
void logOk(const char* fmt, ...)    { va_list a; va_start(a, fmt); logLine(" OK  ", fmt, a); va_end(a); }
void logWarn(const char* fmt, ...)  { va_list a; va_start(a, fmt); logLine(" WARN", fmt, a); va_end(a); }
void logError(const char* fmt, ...) { va_list a; va_start(a, fmt); logLine("ERROR", fmt, a); va_end(a); }
void dbg(const char* fmt, ...) {
  if (!debugOn) return;
  va_list a; va_start(a, fmt); logLine("DEBUG", fmt, a); va_end(a);
}

// ---- CRC-8 (poly 0x07, init 0x00, no reflection). Check value: crc8("123456789") == 0xF4 ----
uint8_t crc8(const char* s, size_t n) {
  uint8_t c = 0;
  while (n--) {
    c ^= (uint8_t)*s++;
    for (int i = 0; i < 8; i++) c = (c & 0x80) ? (uint8_t)((c << 1) ^ 0x07) : (uint8_t)(c << 1);
  }
  return c;
}

// Send one line to the Pi with its checksum:  text*HH
void linkSend(Stream& s, const char* text) {
  s.printf("%s*%02X\n", text, crc8(text, strlen(text)));
}
// Events go to the UART wires, and to the USB cable too once the Pi is on it.
void piSend(const char* text) {
  linkSend(piSerial, text);
  if (usbIsPi) linkSend(Serial, text);
}
// True when a person at the Serial Monitor sent the command (plain-text replies).
static inline bool humanReply() { return replyTo == &Serial && !replyFramed; }

// Check a line that came from the Pi.
//   returns  1 : checksum correct, `line` now holds just the command
//   returns  0 : no checksum on the line (line unchanged)
//   returns -1 : checksum present but wrong or malformed (drop the line)
int checkFrame(String& line) {
  int star = line.lastIndexOf('*');
  if (star < 0) return 0;
  if ((int)line.length() - star != 3 || !isxdigit(line[star + 1]) || !isxdigit(line[star + 2])) return -1;
  uint8_t want = (uint8_t)strtol(line.substring(star + 1).c_str(), NULL, 16);
  if (crc8(line.c_str(), star) != want) return -1;
  line = line.substring(0, star);
  return 1;
}

// Reply to whoever sent the command.
//   USB monitor -> "[ OK  ] text"  /  "[ERROR] text"
//   Pi          -> "ok text*HH"    /  "err text*HH"   (and echoed on USB as [ PI ])
static void sendReply(bool good, const char* fmt, va_list a) {
  char buf[160];
  vsnprintf(buf, sizeof(buf), fmt, a);
  if (humanReply()) {
    Serial.printf("[%8lu] [%s] %s\n", millis(), good ? " OK  " : "ERROR", buf);
  } else {
    char out[180];
    snprintf(out, sizeof(out), "%s %s", good ? "ok" : "err", buf);
    linkSend(*replyTo, out);
    if (debugOn && !usbIsPi) Serial.printf("[%8lu] [ PI ] replied: %s %s\n", millis(), good ? "ok" : "err", buf);
  }
}
void replyOK(const char* fmt, ...)  { va_list a; va_start(a, fmt); sendReply(true,  fmt, a); va_end(a); }
void replyERR(const char* fmt, ...) { va_list a; va_start(a, fmt); sendReply(false, fmt, a); va_end(a); }

// Unsolicited event -> goes to BOTH the Pi and the USB monitor.
void emit(const char* fmt, ...) {
  char buf[128];
  va_list a; va_start(a, fmt);
  vsnprintf(buf, sizeof(buf), fmt, a);
  va_end(a);
  char out[140];
  snprintf(out, sizeof(out), "evt %s", buf);
  piSend(out);
  if (debugOn && !usbIsPi) Serial.printf("[%8lu] [EVENT] %s\n", millis(), buf);
}

// ======================= MOTOR MODULE (2x BTS7960) =======================
// PWM channels (used on ESP32 Arduino core v2; core v3 attaches by pin and ignores them):
//   0 = L_RPWM, 1 = L_LPWM, 2 = R_RPWM, 3 = R_LPWM
void pwmBegin() {
  const int pins[4] = {L_RPWM, L_LPWM, R_RPWM, R_LPWM};
  for (int i = 0; i < 4; i++) {
#if ESP_ARDUINO_VERSION_MAJOR >= 3
    ledcAttach(pins[i], PWM_FREQ, PWM_RES);
#else
    ledcSetup(i, PWM_FREQ, PWM_RES);
    ledcAttachPin(pins[i], i);
#endif
  }
}

static void pwmPin(int ch, int pin, int duty) {
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  (void)ch;
  ledcWrite(pin, duty);
#else
  (void)pin;
  ledcWrite(ch, duty);
#endif
}

// One side (one BTS7960). speed: -MAX_DUTY..+MAX_DUTY, sign = direction.
// The idle half is set to 0 BEFORE the active half is raised, so both halves are never on together.
static void setSide(int chR, int pinR, int chL, int pinL, int speed) {
  speed = constrain(speed, -MAX_DUTY, MAX_DUTY);
  if (speed > 0)      { pwmPin(chL, pinL, 0);      pwmPin(chR, pinR, speed);  }
  else if (speed < 0) { pwmPin(chR, pinR, 0);      pwmPin(chL, pinL, -speed); }
  else                { pwmPin(chR, pinR, 0);      pwmPin(chL, pinL, 0);      }
}

// Soft start / soft stop: drive() only sets the TARGET speed, rampUpdate() (called every loop)
// moves the real speed toward it. A tall robot with a bust on top tips over on sudden starts and stops.
// The ramp also spreads the start-up current of the four motors.
const int RAMP_UP = 8;                      // duty added per RAMP_MS when speeding up (0 -> 200 in about 0.4 s)
const int RAMP_DOWN = 20;                   // duty removed per RAMP_MS when slowing down (200 -> 0 in about 0.15 s)
const unsigned long RAMP_MS = 15;
int tgtL = 0, tgtR = 0;
unsigned long lastRamp = 0;

void driveNow(int l, int r) {               // immediate, no ramp
  curL = constrain(l, -MAX_DUTY, MAX_DUTY);
  curR = constrain(r, -MAX_DUTY, MAX_DUTY);
  setSide(0, L_RPWM, 1, L_LPWM, curL);
  setSide(2, R_RPWM, 3, R_LPWM, curR);
}

void drive(int l, int r) {                  // set the target speed
  tgtL = constrain(l, -MAX_DUTY, MAX_DUTY);
  tgtR = constrain(r, -MAX_DUTY, MAX_DUTY);
}

void stopAll() { tgtL = 0; tgtR = 0; motion = M_IDLE; }   // brakes smoothly

static int rampAxis(int cur, int tgt) {
  if (cur == tgt) return cur;
  if ((cur > 0 && tgt < 0) || (cur < 0 && tgt > 0)) tgt = 0;   // reversing: pass through zero first
  int step = (abs(tgt) < abs(cur)) ? RAMP_DOWN : RAMP_UP;
  if (cur < tgt) return min(cur + step, tgt);
  return max(cur - step, tgt);
}

void rampUpdate() {
  if (millis() - lastRamp < RAMP_MS) return;
  lastRamp = millis();
  if (curL == tgtL && curR == tgtR) return;
  driveNow(rampAxis(curL, tgtL), rampAxis(curR, tgtR));
}

void startTimedMove(int l, int r, unsigned long ms) {
  drive(l, r);
  motion = M_TIMED;
  moveEnd = millis() + ms;
  dbg("Moving: left=%d right=%d for %lu ms", tgtL, tgtR, ms);
}

void startRawDrive(int l, int r) {          // guarded by the watchdog
  drive(l, r);
  motion = M_DRIVE;
  lastDriveCmd = millis();
}

// Camera steering: error = marker x minus frame centre (negative = marker is left)
void steer(int error, int base) {
  int corr = constrain(error / 4, -base, base);   // tune the divisor
  startRawDrive(base + corr, base - corr);
}

// Call every loop: ends timed moves, enforces the watchdog
void motionUpdate() {
  if (motion == M_TIMED && millis() >= moveEnd) {
    stopAll();
    logOk("Move finished, motors stopped.");
    emit("move_done");
  } else if (motion == M_DRIVE && millis() - lastDriveCmd > WATCHDOG_MS) {
    stopAll();
    logWarn("No drive command for %lu ms, motors stopped for safety.", WATCHDOG_MS);
    emit("watchdog_stop");
  }
}

bool motorsInit() {
  pinMode(EN_PIN, OUTPUT);
  digitalWrite(EN_PIN, LOW);                // drivers off while the PWM is set up
  pwmBegin();
  driveNow(0, 0);
  digitalWrite(EN_PIN, HIGH);               // drivers on, all four PWM outputs at 0
  if (MOTOR_PULSE_TEST) {
    logInfo("Motor pulse test: forward then back, 200 ms each.");
    driveNow(CRUISE, CRUISE);   delay(200); driveNow(0, 0); delay(150);
    driveNow(-CRUISE, -CRUISE); delay(200); driveNow(0, 0);
  }
  return true;   // BTS7960 modules are used without current feedback here, so "initialised" is the best we can verify
}

// ======================= AUDIO MODULE =======================
const char* dfErrorText(int c) {
  switch (c) {
    case 1:  return "module busy or SD card not found. Reinsert the card.";
    case 2:  return "module is asleep.";
    case 3:  return "serial receive error. Check the TX/RX wires.";
    case 4:  return "bad checksum. Wiring noise, check the 1k resistor and ground.";
    case 5:  return "track number out of range (that file isn't on the SD card).";
    case 6:  return "track not found.";
    case 7:  return "advert mode error.";
    case 8:  return "SD card read failed. Check the card is FAT32.";
    case 9:  return "module went to sleep.";
    default: return "unknown error.";
  }
}

bool audioInit() {
  dfSerial.begin(9600, SERIAL_8N1, DF_RX, DF_TX);
  for (int attempt = 1; attempt <= AUDIO_RETRIES; attempt++) {
    delay(attempt == 1 ? 1200 : 600);          // DFPlayer needs time to boot
    logInfo("Starting audio, attempt %d of %d...", attempt, AUDIO_RETRIES);
    if (player.begin(dfSerial, true, true)) {
      audioOK = true;
      player.setTimeOut(500);
      player.EQ(DFPLAYER_EQ_NORMAL);
      player.volume(vol);
      delay(200);
      fileCount = player.readFileCounts(DFPLAYER_DEVICE_SD);
      if (fileCount < 0) { delay(300); fileCount = player.readFileCounts(DFPLAYER_DEVICE_SD); }
      return true;
    }
    logWarn("Audio attempt %d failed, retrying.", attempt);
  }
  audioOK = false;
  return false;
}

bool playTrack(int n) {
  if (!audioOK) { replyERR("Audio isn't ready, so I can't play track %d. Type 'status' to check.", n); return false; }
  int maxTrack = (fileCount > 0) ? fileCount : 255;
  if (n < 1 || n > maxTrack) {
    replyERR("Track %d doesn't exist. The SD card has tracks 1 to %d.", n, maxTrack);
    return false;
  }
  player.play(n);
  replyOK("Playing track %d.", n);
  return true;
}

void setVolume(int v) {
  int wanted = v;
  vol = constrain(v, 0, 30);
  if (audioOK) player.volume(vol);
  if (wanted != vol) replyOK("Volume limited to %d (allowed range is 0 to 30).", vol);
  else               replyOK("Volume set to %d.", vol);
}

// Call every loop so DFPlayer messages never pile up
int lastFinished = -1; unsigned long lastFinishedAt = 0;
void audioUpdate() {
  if (!audioOK || !player.available()) return;
  uint8_t type = player.readType();
  int val = player.read();
  switch (type) {
    case DFPlayerPlayFinished:
      // the module reports this twice, so ignore the duplicate
      if (!(val == lastFinished && millis() - lastFinishedAt < 800)) {
        logOk("Finished playing track %d.", val);
        emit("audio_done %d", val);
      }
      lastFinished = val; lastFinishedAt = millis();
      break;
    case DFPlayerError:
      logError("Audio problem (code %d): %s", val, dfErrorText(val));
      emit("audio_error %d", val);
      break;
    case DFPlayerCardRemoved:  logWarn("SD card was removed!"); emit("sd_removed");  break;
    case DFPlayerCardInserted: logOk("SD card inserted.");      emit("sd_inserted"); break;
    default: break;
  }
}

// ======================= SELF TEST =======================
void selfTest() {
  Serial.println();
  Serial.println("==================================================");
  Serial.printf (" %s  v%s\n", FW_NAME, FW_VERSION);
  Serial.println(" by Albert \"PK\" Baiden-Amissah | A3PK Labs");
  Serial.println(" \"Build. Break. Learn. Repeat.\"");
  Serial.println("==================================================");
  Serial.println(" Running start-up checks...");
  Serial.println();

  bool mOK = motorsInit();
  if (mOK) logOk  ("[1/3] Motors: 2x BTS7960 set up (4 wheels), motors stopped.");
  else     logError("[1/3] Motors: setup failed.");

  bool aOK = AUDIO_ENABLED ? audioInit() : false;
  if (!AUDIO_ENABLED) {
    logInfo("[2/3] Audio: disabled in settings (AUDIO_ENABLED = false).");
    aOK = true;                               // not a fault, so don't report "problems"
    audioOK = false;
  } else if (aOK) {
    logOk("[2/3] Audio: DFPlayer working. Volume %d, %d tracks on the SD card.", vol, fileCount);
    if (fileCount < EXPECTED_TRACKS)
      logWarn("      Expected %d tracks but found %d. Some voice lines are missing.", EXPECTED_TRACKS, fileCount);
  } else {
    logError("[2/3] Audio: DFPlayer not responding.");
    logError("      Check: 5V power, TX/RX not swapped, 1k resistor, SD card FAT32 and inserted.");
    logWarn ("      The robot will run WITHOUT sound.");
  }

  piSerial.begin(PI_BAUD, SERIAL_8N1, PI_RX, PI_TX);
  logOk("[3/3] Pi link: listening at %ld baud (ESP RX=GPIO%d, TX=GPIO%d).", PI_BAUD, PI_RX, PI_TX);

  if (aOK && BOOT_CHIME_TRACK > 0) player.play(BOOT_CHIME_TRACK);

  Serial.println();
  Serial.println("--------------------------------------------------");
  if (mOK && aOK) Serial.println(" RESULT: ALL SYSTEMS READY");
  else            Serial.println(" RESULT: READY, BUT WITH PROBLEMS (see above)");
  Serial.println(" Waiting for commands from the Pi or this monitor.");
  Serial.println(" Type ?  to see the command list.");
  Serial.println("--------------------------------------------------");
  emit("ready audio=%d files=%d", audioOK ? 1 : 0, fileCount);
}

// ======================= COMMAND PARSER =======================
void printHelp(Stream& s) {
  s.println("---- COMMANDS (same from Pi or Serial Monitor) ----");
  s.println(" <n> | t<n>        play track n");
  s.println(" table <1-5>       play 'going to table n' line");
  s.println(" arrived excuse lost returning coming lowbat   named lines");
  s.println(" v<0-30> | + | -   volume");
  s.println(" pause | resume | stopaudio");
  s.println(" f|b|l|r [ms]      timed move (default 1500/800 ms)");
  s.println(" m <L> <R>         raw drive -255..255 (watchdog stops it)");
  s.println(" e<error>          steer from camera error, e.g. e-40");
  s.println(" s                 STOP motors now");
  s.println(" d | status        audio check / full status");
  s.println(" ping              replies pong");
  s.println(" debug 0|1         debug output off/on");
  s.println("---------------------------------------------------");
}

bool isDigits(const String& s) {
  if (!s.length()) return false;
  for (unsigned i = 0; i < s.length(); i++) if (!isDigit(s[i])) return false;
  return true;
}
bool isInt(const String& s) {
  if (!s.length()) return false;
  unsigned i = (s[0] == '-' || s[0] == '+') ? 1 : 0;
  if (i >= s.length()) return false;
  for (; i < s.length(); i++) if (!isDigit(s[i])) return false;
  return true;
}

void printStatus() {
  const char* mo = motion == M_IDLE ? "idle" : motion == M_TIMED ? "timed move" : "raw drive";
  if (humanReply()) {
    Serial.println("---- STATUS ----");
    Serial.printf(" Audio  : %s (volume %d, %d tracks)\n", audioOK ? "working" : "NOT working", vol, fileCount);
    Serial.printf(" Motors : %s (left=%d right=%d)\n", mo, curL, curR);
    Serial.printf(" Pi     : %s\n", piSeen ? "has sent commands" : "nothing received yet");
    Serial.printf(" Noise  : %lu garbage lines ignored, %lu bad-checksum lines rejected\n", noiseLines, crcErrors);
    Serial.printf(" Uptime : %lu s\n", millis() / 1000);
    Serial.println("----------------");
  } else {
    char out[160];
    snprintf(out, sizeof(out), "ok status audio=%d vol=%d files=%d motion=%s L=%d R=%d noise=%lu crc=%lu up=%lus",
             audioOK, vol, fileCount, mo, curL, curR, noiseLines, crcErrors, millis() / 1000);
    linkSend(*replyTo, out);
  }
}

void handleCommand(String line, Stream& src, const char* srcName) {
  replyTo = &src;
  line.trim();
  line.toLowerCase();
  if (!line.length()) return;
  if (!humanReply()) piSeen = true;
  dbg("Received from %s: '%s'", srcName, line.c_str());

  int sp = line.indexOf(' ');
  String w    = (sp < 0) ? line : line.substring(0, sp);
  String rest = (sp < 0) ? ""   : line.substring(sp + 1);
  rest.trim();

  // ---- compact forms ----
  if (w == "+") { setVolume(vol + 2); return; }
  if (w == "-") { setVolume(vol - 2); return; }
  if (isDigits(w)) { playTrack(w.toInt()); return; }
  if (w.length() > 1 && w[0] == 't' && isDigits(w.substring(1))) { playTrack(w.substring(1).toInt()); return; }
  if (w[0] == 'v' && w.length() > 1 && isInt(w.substring(1))) { setVolume(w.substring(1).toInt()); return; }
  if (w[0] == 'v' && w.length() == 1 && isInt(rest))          { setVolume(rest.toInt()); return; }
  if (w[0] == 'e' && w.length() > 1 && isInt(w.substring(1))) { steer(w.substring(1).toInt(), CRUISE); if (humanReply()) replyOK("Steering with error %d.", (int)w.substring(1).toInt()); return; }
  if (w == "e" && isInt(rest))                                { steer(rest.toInt(), CRUISE); if (humanReply()) replyOK("Steering with error %d.", (int)rest.toInt()); return; }

  // ---- motion ----
  if (w == "f" || w == "b" || w == "l" || w == "r") {
    unsigned long ms = (w == "f" || w == "b") ? 1500 : 800;
    if (isDigits(rest)) ms = constrain(rest.toInt(), 50, 5000);
    const char* name;
    if      (w == "f") { startTimedMove( CRUISE,  CRUISE, ms); name = "forward"; }
    else if (w == "b") { startTimedMove(-CRUISE, -CRUISE, ms); name = "backward"; }
    else if (w == "l") { startTimedMove(-TURN,    TURN,   ms); name = "turning left"; }
    else               { startTimedMove( TURN,   -TURN,   ms); name = "turning right"; }
    replyOK("Moving %s for %lu ms.", name, ms);
    return;
  }
  if (w == "m") {
    int l, r;
    if (sscanf(rest.c_str(), "%d %d", &l, &r) == 2) { startRawDrive(l, r); if (humanReply()) replyOK("Driving left=%d right=%d (stops if no new command in %lu ms).", tgtL, tgtR, WATCHDOG_MS); }
    else replyERR("Usage: m <left> <right>, for example: m 150 150");
    return;
  }
  if (w == "s" || w == "stop") { stopAll(); replyOK("Motors stopped."); return; }

  // ---- audio ----
  if (w == "table") {
    int n = rest.toInt();
    if (n >= 1 && n <= 5) playTrack(TRK_TABLE_BASE + n);
    else replyERR("Table must be 1 to 5, for example: table 3");
    return;
  }
  if (w == "arrived")   { playTrack(TRK_ARRIVED);     return; }
  if (w == "excuse")    { playTrack(TRK_EXCUSE_ME);   return; }
  if (w == "lost")      { playTrack(TRK_LOST);        return; }
  if (w == "returning") { playTrack(TRK_RETURNING);   return; }
  if (w == "coming")    { playTrack(TRK_COMING);      return; }
  if (w == "lowbat")    { playTrack(TRK_LOW_BATTERY); return; }
  if (w == "pause")     { if (audioOK) player.pause(); replyOK("Audio paused.");  return; }
  if (w == "resume")    { if (audioOK) player.start(); replyOK("Audio resumed."); return; }
  if (w == "stopaudio") { if (audioOK) player.stop();  replyOK("Audio stopped.");  return; }

  // ---- diagnostics ----
  if (w == "d") {
    if (audioOK) {
      fileCount = player.readFileCounts(DFPLAYER_DEVICE_SD);
      replyOK("Audio working. Volume %d, %d tracks on SD, last track %d.",
              player.readVolume(), fileCount, player.readCurrentFileNumber(DFPLAYER_DEVICE_SD));
    } else replyERR("Audio is NOT working. Check power, wiring and the SD card.");
    return;
  }
  if (w == "status") { printStatus(); return; }
  if (w == "ping")   { replyOK("pong"); return; }
  if (w == "debug")  { debugOn = (rest != "0"); replyOK("Debug messages %s.", debugOn ? "ON" : "OFF"); return; }
  if (w == "?" || w == "help") {
    if (humanReply()) printHelp(src); else replyOK("Command list is printed on the USB monitor (type ?).");
    return;
  }

  replyERR("I don't know the command '%s'. Type ? to see the list.", w.c_str());
}

// ======================= NON-BLOCKING LINE READER =======================
// Only returns a line when a full, clean, printable line has arrived.
// Noise (non-printable bytes, overlong lines) is dropped and counted.
bool readLine(Stream& s, LineReader& lr, String& out) {
  while (s.available()) {
    char c = s.read();
    if (c == '\r') continue;
    if (c == '\n') {
      lr.buf[lr.n] = 0;
      bool good = lr.n > 0 && !lr.dirty && !lr.overflow;
      if (lr.dirty || lr.overflow) noiseLines++;
      out = lr.buf;
      lr.n = 0; lr.dirty = false; lr.overflow = false;
      if (good) return true;
      continue;
    }
    if (c < 32 || c > 126) { lr.dirty = true; continue; }
    if (lr.n < sizeof(lr.buf) - 1) lr.buf[lr.n++] = c; else lr.overflow = true;
  }
  return false;
}

// ======================= MAIN =======================
void setup() {
  Serial.begin(115200);
  delay(500);
  selfTest();
}

void loop() {
  String line;
  if (readLine(Serial, serialLR, line)) {
    int f = checkFrame(line);                       // framed = the Pi on the USB cable, plain = a person
    if (f == 1) {
      usbIsPi = true;
      replyFramed = true;
      handleCommand(line, Serial, "USB-PI");
    } else if (f == -1) {
      crcErrors++;
      replyTo = &Serial; replyFramed = true;
      replyERR("crc");                              // lets the Pi know to resend
    } else {
      replyFramed = false;
      handleCommand(line, Serial, "USB");
    }
  }
  if (readLine(piSerial, piLR, line)) {
    replyFramed = false;
    int f = checkFrame(line);                       // 1 = valid checksum, 0 = none, -1 = wrong
    if (f == 1 || (f == 0 && !PI_REQUIRE_CRC)) {
      handleCommand(line, piSerial, "PI");
    } else {
      crcErrors++;                                  // corrupted or unframed: never act on it
      dbg("Dropped Pi line with %s checksum: '%s'", f == 0 ? "missing" : "bad", line.c_str());
      replyTo = &piSerial;
      if (f == -1) replyERR("crc");                 // lets the Pi know to resend
    }
  }

  audioUpdate();
  motionUpdate();
  rampUpdate();

  if (debugOn && millis() - lastHeartbeat > HEARTBEAT_MS) {
    lastHeartbeat = millis();
    const char* mo = motion == M_IDLE ? "idle" : motion == M_TIMED ? "timed move" : "raw drive";
    logInfo("Alive. Motors: %s | Audio: %s | Volume: %d | Pi: %s | Noise ignored: %lu",
            mo, audioOK ? "ok" : "OFF", vol, piSeen ? "connected" : "quiet", noiseLines);
  }
}
