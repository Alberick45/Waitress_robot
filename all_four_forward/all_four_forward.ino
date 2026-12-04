// ALL FOUR WHEELS FORWARD TOGETHER - plain HIGH/LOW, same method as the
// working pin check (no PWM). Left side starts first, right side 0.3 s later,
// so the four motors don't all pull their start-up current at the same instant.
//
// Left : GPIO25 -> RPWM, GPIO26 -> LPWM
// Right: GPIO21 -> RPWM, GPIO22 -> LPWM
// GPIO27 -> R_EN + L_EN on both modules.
//
// Serial Monitor (115200): 's' = stop, 'g' = go again.

const int L_RPWM = 25, L_LPWM = 26;
const int R_RPWM = 21, R_LPWM = 22;
const int EN_PIN = 27;

void stopAll() {
  digitalWrite(L_RPWM, LOW); digitalWrite(L_LPWM, LOW);
  digitalWrite(R_RPWM, LOW); digitalWrite(R_LPWM, LOW);
}

void goForward() {
  digitalWrite(L_LPWM, LOW); digitalWrite(R_LPWM, LOW);
  digitalWrite(L_RPWM, HIGH);   // left side on
  delay(300);
  digitalWrite(R_RPWM, HIGH);   // right side on
}

void setup() {
  Serial.begin(115200);
  pinMode(L_RPWM, OUTPUT); pinMode(L_LPWM, OUTPUT);
  pinMode(R_RPWM, OUTPUT); pinMode(R_LPWM, OUTPUT);
  pinMode(EN_PIN, OUTPUT);
  stopAll();
  digitalWrite(EN_PIN, HIGH);
  Serial.println("All four forward in 2 s...  ('s' = stop, 'g' = go)");
  delay(2000);
  goForward();
  Serial.println("ALL FOUR FORWARD");
}

void loop() {
  if (!Serial.available()) return;
  char c = Serial.read();
  if (c == 's') { stopAll();   Serial.println("STOPPED"); }
  if (c == 'g') { goForward(); Serial.println("ALL FOUR FORWARD"); }
}
