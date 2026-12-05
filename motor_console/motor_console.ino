// MOTOR CONSOLE - starts STOPPED. Control from the Serial Monitor (115200).
// ESP32 + 2x BTS7960 (one per side, two TT motors in parallel on each).
// Left : GPIO25 -> RPWM, GPIO26 -> LPWM
// Right: GPIO21 -> RPWM, GPIO22 -> LPWM
// GPIO27 -> R_EN + L_EN on both modules.
//
// Commands (type the letter, press Enter):
//   f = all forward     b = all backward
//   l = LEFT side only  r = RIGHT side only   (forward)
//   s = stop
//   1..9 = speed 10%..90%,  0 = 100%
//   ? = show status

const int L_RPWM = 25, L_LPWM = 26;
const int R_RPWM = 21, R_LPWM = 22;
const int EN_PIN = 27;

const int PWM_FREQ = 20000;
const int PWM_RES  = 8;

int speedDuty = 255;   // 0..255
int curL = 0, curR = 0; // current commanded speeds, -255..255

void setSide(int rpwm, int lpwm, int v) {
  if (v >= 0) { ledcWrite(lpwm, 0); ledcWrite(rpwm, v); }
  else        { ledcWrite(rpwm, 0); ledcWrite(lpwm, -v); }
}

void apply(int l, int r) { setSide(L_RPWM, L_LPWM, l); setSide(R_RPWM, R_LPWM, r); }

// Ramp from current speeds to target over ~0.5 s (softer on the supply).
void rampTo(int l, int r) {
  const int steps = 25;
  int l0 = curL, r0 = curR;
  for (int i = 1; i <= steps; i++) {
    apply(l0 + (l - l0) * i / steps, r0 + (r - r0) * i / steps);
    delay(20);
  }
  curL = l; curR = r;
}

void status() {
  Serial.printf("speed=%d%%  L=%d  R=%d\n", speedDuty * 100 / 255, curL, curR);
}

void setup() {
  Serial.begin(115200);
  pinMode(EN_PIN, OUTPUT);
  digitalWrite(EN_PIN, LOW);
  ledcAttach(L_RPWM, PWM_FREQ, PWM_RES);
  ledcAttach(L_LPWM, PWM_FREQ, PWM_RES);
  ledcAttach(R_RPWM, PWM_FREQ, PWM_RES);
  ledcAttach(R_LPWM, PWM_FREQ, PWM_RES);
  apply(0, 0);
  digitalWrite(EN_PIN, HIGH);
  Serial.println("MOTOR CONSOLE - STOPPED. f/b/l/r/s, 1-9/0 speed, ?");
  status();
}

void loop() {
  if (!Serial.available()) return;
  char c = Serial.read();
  switch (c) {
    case 'f': rampTo(speedDuty, speedDuty);   Serial.print("ALL FORWARD   "); status(); break;
    case 'b': rampTo(-speedDuty, -speedDuty); Serial.print("ALL BACKWARD  "); status(); break;
    case 'l': rampTo(speedDuty, 0);           Serial.print("LEFT ONLY     "); status(); break;
    case 'r': rampTo(0, speedDuty);           Serial.print("RIGHT ONLY    "); status(); break;
    case 's': apply(0, 0); curL = curR = 0;   Serial.print("STOP          "); status(); break;
    case '?': status(); break;
    default:
      if (c >= '0' && c <= '9') {
        int pct = (c == '0') ? 100 : (c - '0') * 10;
        speedDuty = pct * 255 / 100;
        Serial.printf("speed set to %d%% (applies on next f/b/l/r)\n", pct);
      }
  }
}
