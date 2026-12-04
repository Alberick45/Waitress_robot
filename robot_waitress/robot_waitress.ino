// Waitress robot: L298N motors + DFPlayer audio (with diagnostics)
#include <HardwareSerial.h>
#include <DFRobotDFPlayerMini.h>

// ======================= PINS & SETTINGS =======================
// L298N
const int L_EN  = 25;   // ENA (PWM)
const int L_IN1 = 26;
const int L_IN2 = 27;
const int R_EN  = 32;   // ENB (PWM)
const int R_IN3 = 33;
const int R_IN4 = 23;

const int PWM_FREQ = 5000;    // L298N is slow, 5 kHz is fine
const int PWM_RES  = 8;       // 0..255
const int MAX_DUTY = 255;
const int CRUISE   = 180;
const int TURN     = 160;

// DFPlayer (UART2)
const int DF_RX = 16;   // ESP RX  <- DFPlayer TX
const int DF_TX = 17;   // ESP TX  -> 1k resistor -> DFPlayer RX

// Pi link (UART1)
HardwareSerial piSerial(1);
const int PI_RX = 18;
const int PI_TX = 19;

enum Track {
  TRK_TABLE_BASE   = 14,  // table n -> 14 + n
  TRK_ARRIVED      = 20,
  TRK_EXCUSE_ME    = 21,
  TRK_LOST         = 22,
  TRK_RETURNING    = 23,
  TRK_COMING       = 24,
  TRK_LOW_BATTERY  = 25
};

// ======================= MOTOR MODULE (L298N) =======================
void pwmSetup(int pin) {
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcAttach(pin, PWM_FREQ, PWM_RES);
#else
  static int nextChannel = 0;
  ledcSetup(nextChannel, PWM_FREQ, PWM_RES);
  ledcAttachPin(pin, nextChannel);
  nextChannel++;
#endif
}

// duty write by pin (v2 core needs the channel, so we track two)
int chL = 0, chR = 1;
void pwmWriteL(int duty) {
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcWrite(L_EN, duty);
#else
  ledcWrite(chL, duty);
#endif
}
void pwmWriteR(int duty) {
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcWrite(R_EN, duty);
#else
  ledcWrite(chR, duty);
#endif
}

void setMotor(int in1, int in2, bool isLeft, int speed) {
  speed = constrain(speed, -MAX_DUTY, MAX_DUTY);
  if (speed > 0)      { digitalWrite(in1, HIGH); digitalWrite(in2, LOW); }
  else if (speed < 0) { digitalWrite(in1, LOW);  digitalWrite(in2, HIGH); }
  else                { digitalWrite(in1, LOW);  digitalWrite(in2, LOW); }
  if (isLeft) pwmWriteL(abs(speed)); else pwmWriteR(abs(speed));
}

void drive(int leftSpeed, int rightSpeed) {
  setMotor(L_IN1, L_IN2, true,  leftSpeed);
  setMotor(R_IN3, R_IN4, false, rightSpeed);
}

void stopAll()                   { drive(0, 0); }
void moveForward(int s = CRUISE) { drive(s, s); }
void moveBackward(int s = CRUISE){ drive(-s, -s); }
void spinRight(int s = TURN)     { drive(s, -s); }
void spinLeft(int s = TURN)      { drive(-s, s); }

void steer(int error, int base = CRUISE) {
  int correction = constrain(error / 4, -base, base);
  drive(base + correction, base - correction);
}

void motorsInit() {
  pinMode(L_IN1, OUTPUT); pinMode(L_IN2, OUTPUT);
  pinMode(R_IN3, OUTPUT); pinMode(R_IN4, OUTPUT);
  pwmSetup(L_EN);   // channel 0 on v2 core
  pwmSetup(R_EN);   // channel 1 on v2 core
  stopAll();
  Serial.println("Motors: L298N ready");
}

// ======================= AUDIO MODULE =======================
HardwareSerial dfSerial(2);
DFRobotDFPlayerMini player;
int vol = 24;
bool audioOK = false;

const char* dfErrorText(int code) {
  switch (code) {
    case 1:  return "module busy / no SD card found";
    case 2:  return "module asleep";
    case 3:  return "serial receive error";
    case 4:  return "bad checksum";
    case 5:  return "track number out of range (file not found)";
    case 6:  return "track not found";
    case 7:  return "insertion error";
    case 8:  return "SD card read failed";
    case 9:  return "entered sleep mode";
    default: return "unknown";
  }
}

void audioDiag() {
  Serial.println("---- AUDIO CHECK ----");
  Serial.printf("DFPlayer ready: %s\n", audioOK ? "YES" : "NO");
  if (!audioOK) { Serial.println("---------------------"); return; }
  Serial.printf("Volume: %d\n", player.readVolume());
  Serial.printf("SD files: %d\n", player.readFileCounts(DFPLAYER_DEVICE_SD));
  Serial.printf("Current track: %d\n", player.readCurrentFileNumber(DFPLAYER_DEVICE_SD));
  Serial.println("---------------------");
}

bool audioInit() {
  dfSerial.begin(9600, SERIAL_8N1, DF_RX, DF_TX);
  delay(1000);   // give the module time to boot
  Serial.println("Starting DFPlayer...");
  if (!player.begin(dfSerial, true, true)) {
    Serial.println("DFPlayer FAILED. Check: TX/RX swapped? 1k resistor? 5V? SD inserted + FAT32?");
    audioOK = false;
    return false;
  }
  audioOK = true;
  player.setTimeOut(500);
  player.EQ(DFPLAYER_EQ_NORMAL);
  player.volume(vol);
  Serial.println("DFPlayer OK");
  audioDiag();
  return true;
}

void playTrack(int n) {
  if (!audioOK) { Serial.println("Audio not ready, can't play"); return; }
  Serial.printf("Playing track %d\n", n);
  player.play(n);
}
void setVolume(int v) {
  vol = constrain(v, 0, 30);
  if (audioOK) player.volume(vol);
  Serial.printf("Volume: %d\n", vol);
}
void volumeUp()   { setVolume(vol + 2); }
void volumeDown() { setVolume(vol - 2); }

void audioUpdate() {
  if (audioOK && player.available()) {
    uint8_t type = player.readType();
    int val = player.read();
    if (type == DFPlayerError) {
      Serial.printf("DFPlayer error %d: %s\n", val, dfErrorText(val));
    } else if (type == DFPlayerPlayFinished) {
      Serial.printf("Finished track %d\n", val);
    } else if (type == DFPlayerCardRemoved) {
      Serial.println("SD card removed!");
    } else if (type == DFPlayerCardInserted) {
      Serial.println("SD card inserted");
    }
  }
}

// ======================= NON-BLOCKING TIMED MOVE =======================
unsigned long moveEndTime = 0;
bool moveActive = false;

void startTimedMove(int left, int right, unsigned long ms) {
  drive(left, right);
  moveEndTime = millis() + ms;
  moveActive = true;
}

void timedMoveUpdate() {
  if (moveActive && millis() >= moveEndTime) {
    stopAll();
    moveActive = false;
    Serial.println("Move done");
  }
}

// ======================= COMMANDS =======================
// 3 or t3 = play track | +/- vol | v20 = set volume | d = audio check
// f b l r s = motors
void handleCommand(String cmd) {
  cmd.trim();
  if (cmd.length() == 0) return;

  if (isDigit(cmd[0]))                { playTrack(cmd.toInt()); }
  else if (cmd[0] == 't' || cmd[0] == 'T') { playTrack(cmd.substring(1).toInt()); }
  else if (cmd == "+")                { volumeUp(); }
  else if (cmd == "-")                { volumeDown(); }
  else if (cmd[0] == 'v' || cmd[0] == 'V') { setVolume(cmd.substring(1).toInt()); }
  else if (cmd == "d")                { audioDiag(); }
  else if (cmd == "f") { Serial.println("Forward");  startTimedMove(CRUISE, CRUISE, 1500); }
  else if (cmd == "b") { Serial.println("Backward"); startTimedMove(-CRUISE, -CRUISE, 1500); }
  else if (cmd == "l") { Serial.println("Left");     startTimedMove(-TURN, TURN, 800); }
  else if (cmd == "r") { Serial.println("Right");    startTimedMove(TURN, -TURN, 800); }
  else if (cmd == "s") { Serial.println("Stop");     stopAll(); moveActive = false; }
  else if (cmd[0] == 'e') { steer(cmd.substring(1).toInt()); }
  else Serial.println("Commands: <n> play | v<n> | + - | d check | f b l r s");
}

// ======================= MAIN =======================
void setup() {
  Serial.begin(115200);
  delay(500);
  motorsInit();
  audioInit();
  piSerial.begin(115200, SERIAL_8N1, PI_RX, PI_TX);
  piSerial.setTimeout(20);
  Serial.println("Robot ready. Type d for audio check, or a track number.");
}

void loop() {
  audioUpdate();
  timedMoveUpdate();

  if (Serial.available()) {
    handleCommand(Serial.readStringUntil('\n'));
  }
  if (piSerial.available()) {
    String msg = piSerial.readStringUntil('\n');
    handleCommand(msg);
    piSerial.println("ack: " + msg);
  }
}