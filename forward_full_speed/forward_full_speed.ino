// ALL FOUR WHEELS FORWARD AT FULL SPEED, NONSTOP.
// ESP32 + 2x BTS7960 (one per side, two TT motors in parallel on each).
// Left : GPIO25 -> RPWM, GPIO26 -> LPWM
// Right: GPIO21 -> RPWM, GPIO22 -> LPWM
// GPIO27 -> R_EN + L_EN on both modules.
//
// Ramps up over ~1 s (gentler on the 6V supply than an instant start),
// then holds full speed forever. Type 's' in the Serial Monitor to stop,
// 'g' to go again.

const int L_RPWM = 25, L_LPWM = 26;
const int R_RPWM = 21, R_LPWM = 22;
const int EN_PIN = 27;

const int PWM_FREQ = 20000;
const int PWM_RES  = 8;
const int FULL     = 255;

bool running = true;

void setAll(int duty) {
  ledcWrite(L_LPWM, 0);
  ledcWrite(R_LPWM, 0);
  ledcWrite(L_RPWM, duty);
  ledcWrite(R_RPWM, duty);
}

void rampTo(int target) {
  for (int d = 0; d <= target; d += 5) {
    setAll(d);
    delay(20);
  }
  setAll(target);
}

void setup() {
  Serial.begin(115200);
  pinMode(EN_PIN, OUTPUT);
  digitalWrite(EN_PIN, LOW);
  ledcAttach(L_RPWM, PWM_FREQ, PWM_RES);
  ledcAttach(L_LPWM, PWM_FREQ, PWM_RES);
  ledcAttach(R_RPWM, PWM_FREQ, PWM_RES);
  ledcAttach(R_LPWM, PWM_FREQ, PWM_RES);
  setAll(0);
  digitalWrite(EN_PIN, HIGH);
  Serial.println("Full speed forward in 2 s...  ('s' = stop, 'g' = go)");
  delay(2000);
  rampTo(FULL);
  Serial.println("FORWARD, FULL SPEED");
}

void loop() {
  if (Serial.available()) {
    char c = Serial.read();
    if (c == 's' && running) {
      setAll(0);
      running = false;
      Serial.println("STOPPED");
    } else if (c == 'g' && !running) {
      rampTo(FULL);
      running = true;
      Serial.println("FORWARD, FULL SPEED");
    }
  }
}
