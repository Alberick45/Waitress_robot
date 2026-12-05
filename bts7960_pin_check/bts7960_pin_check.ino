// BTS7960 PIN CHECK - no PWM, just plain HIGH/LOW at full power.
// Runs each module on its own so you can tell which one is failing,
// and holds each state for 4 s so you can measure with a multimeter.
//
// Left module : GPIO25 -> RPWM, GPIO26 -> LPWM
// Right module: GPIO21 -> RPWM, GPIO22 -> LPWM
// GPIO27 -> R_EN + L_EN on BOTH modules (all four EN pins)
//
// While a motor should be running, measure to GND:
//   all four EN pins ~3.3 V, the active RPWM/LPWM ~3.3 V, B+ to B- stays near 6 V.
// If the Serial Monitor keeps printing "BOOT", the supply is browning out the ESP32.

const int L_RPWM = 25, L_LPWM = 26;
const int R_RPWM = 21, R_LPWM = 22;
const int EN_PIN = 27;

void allLow() {
  digitalWrite(L_RPWM, LOW); digitalWrite(L_LPWM, LOW);
  digitalWrite(R_RPWM, LOW); digitalWrite(R_LPWM, LOW);
}

void run(const char *name, int pin) {
  Serial.println(name);
  allLow();
  digitalWrite(pin, HIGH);
  delay(4000);
  allLow();
  Serial.println("  stop");
  delay(1500);
}

void setup() {
  Serial.begin(115200);
  delay(500);
  Serial.println("BOOT - pin check starting");
  pinMode(L_RPWM, OUTPUT); pinMode(L_LPWM, OUTPUT);
  pinMode(R_RPWM, OUTPUT); pinMode(R_LPWM, OUTPUT);
  pinMode(EN_PIN, OUTPUT);
  allLow();
  digitalWrite(EN_PIN, HIGH);
  delay(2000);
}

void loop() {
  run("LEFT  forward (GPIO25 high)", L_RPWM);
  run("LEFT  reverse (GPIO26 high)", L_LPWM);
  run("RIGHT forward (GPIO21 high)", R_RPWM);
  run("RIGHT reverse (GPIO22 high)", R_LPWM);
  Serial.println("--- cycle done ---");
  delay(3000);
}
