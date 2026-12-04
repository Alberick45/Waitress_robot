// ====================================================================
//  WAITRESS ROBOT - MOTOR TEST, CONTINUOUS            (ESP32 + L298N)
//  Same pins as the main firmware. No audio, no Pi link.
//
//  Motors do NOT start by themselves. Type a command and the robot keeps
//  moving until you stop it. Serial Monitor: 115200 baud, "Newline".
//
//    f  forward        b  backward       l  spin left      r  spin right
//    1  left wheel fwd 2  left wheel back 3  right wheel fwd 4  right wheel back
//    +  faster (+15)   -  slower (-15)   (works while moving)
//    s  or ANY other key  =  STOP
//
//  Speed changes smoothly (soft start / soft stop) so a tall robot doesn't tip.
//  KEEP THE WHEELS OFF THE GROUND FOR THE FIRST RUN.
// ====================================================================

#include <Arduino.h>

// ---- L298N pins (identical to the main firmware) ----
const int L_EN  = 25;   // ENA (PWM)  - ENA jumper cap removed
const int L_IN1 = 26;
const int L_IN2 = 27;
const int R_EN  = 32;   // ENB (PWM)  - ENB jumper cap removed
const int R_IN3 = 33;
const int R_IN4 = 23;

const int PWM_FREQ = 5000;
const int PWM_RES  = 8;                 // 0..255
const int MAX_DUTY = 255;

int  testSpeed = 200;                   // 60..255, change with + and -
const int RAMP_STEP = 8;                // duty change per RAMP_EVERY_MS
const unsigned long RAMP_EVERY_MS = 15; // 0 -> 200 takes about 0.4 s

int targetL = 0, targetR = 0;           // where we want the wheels to be
int curL = 0,    curR = 0;              // where they are now
unsigned long lastRamp = 0;
char mode = 's';                        // last drive command, so +/- can update it

// ---------------- PWM (works on ESP32 core v2 and v3) ----------------
void pwmBegin() {
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcAttach(L_EN, PWM_FREQ, PWM_RES);
  ledcAttach(R_EN, PWM_FREQ, PWM_RES);
#else
  ledcSetup(0, PWM_FREQ, PWM_RES); ledcAttachPin(L_EN, 0);
  ledcSetup(1, PWM_FREQ, PWM_RES); ledcAttachPin(R_EN, 1);
#endif
}

void pwmWrite(bool left, int duty) {
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcWrite(left ? L_EN : R_EN, duty);
#else
  ledcWrite(left ? 0 : 1, duty);
#endif
}

void setMotor(int in1, int in2, bool left, int speed) {
  speed = constrain(speed, -MAX_DUTY, MAX_DUTY);
  if (speed > 0)      { digitalWrite(in1, HIGH); digitalWrite(in2, LOW);  }
  else if (speed < 0) { digitalWrite(in1, LOW);  digitalWrite(in2, HIGH); }
  else                { digitalWrite(in1, LOW);  digitalWrite(in2, LOW);  }
  pwmWrite(left, abs(speed));
}

void applyNow(int l, int r) {
  curL = l; curR = r;
  setMotor(L_IN1, L_IN2, true,  curL);
  setMotor(R_IN3, R_IN4, false, curR);
}

// Move the current speed one small step toward the target (soft start and stop)
int stepToward(int cur, int target) {
  if (cur < target) return min(cur + RAMP_STEP, target);
  if (cur > target) return max(cur - RAMP_STEP, target);
  return cur;
}

void rampUpdate() {
  if (millis() - lastRamp < RAMP_EVERY_MS) return;
  lastRamp = millis();
  if (curL == targetL && curR == targetR) return;
  // reversing direction: go through zero first, never flip the H-bridge at full speed
  int nl = ((curL > 0 && targetL < 0) || (curL < 0 && targetL > 0)) ? stepToward(curL, 0) : stepToward(curL, targetL);
  int nr = ((curR > 0 && targetR < 0) || (curR < 0 && targetR > 0)) ? stepToward(curR, 0) : stepToward(curR, targetR);
  applyNow(nl, nr);
}

void stopHard() {                       // immediate stop, no ramp
  targetL = targetR = 0;
  applyNow(0, 0);
  mode = 's';
}

void go(char m) {
  mode = m;
  int v = testSpeed;
  switch (m) {
    case 'f': targetL =  v; targetR =  v; Serial.printf("FORWARD  at %d  (any key stops)\n", v);       break;
    case 'b': targetL = -v; targetR = -v; Serial.printf("BACKWARD at %d  (any key stops)\n", v);       break;
    case 'l': targetL = -v; targetR =  v; Serial.printf("SPIN LEFT at %d  (any key stops)\n", v);      break;
    case 'r': targetL =  v; targetR = -v; Serial.printf("SPIN RIGHT at %d  (any key stops)\n", v);     break;
    case '1': targetL =  v; targetR =  0; Serial.printf("LEFT wheel forward at %d  (any key stops)\n", v);  break;
    case '2': targetL = -v; targetR =  0; Serial.printf("LEFT wheel backward at %d  (any key stops)\n", v); break;
    case '3': targetL =  0; targetR =  v; Serial.printf("RIGHT wheel forward at %d  (any key stops)\n", v); break;
    case '4': targetL =  0; targetR = -v; Serial.printf("RIGHT wheel backward at %d  (any key stops)\n", v);break;
  }
}

void printHelp() {
  Serial.println("f/b = forward/back | l/r = spin | 1/2 left wheel | 3/4 right wheel");
  Serial.println("+ / - = speed       | s or ANY other key = STOP");
}

void setup() {
  Serial.begin(115200);
  delay(500);
  pinMode(L_IN1, OUTPUT); pinMode(L_IN2, OUTPUT);
  pinMode(R_IN3, OUTPUT); pinMode(R_IN4, OUTPUT);
  pwmBegin();
  stopHard();
  Serial.println();
  Serial.println("==================================================");
  Serial.println(" WAITRESS ROBOT - MOTOR TEST (continuous)");
  Serial.println(" Motors are OFF. Wheels off the ground for the first run.");
  Serial.printf (" Speed %d (+ / - to change)\n", testSpeed);
  Serial.println("==================================================");
  printHelp();
}

void loop() {
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\r' || c == '\n') continue;
    char k = c | 0x20;                           // lower-case
    switch (k) {
      case 'f': case 'b': case 'l': case 'r':
      case '1': case '2': case '3': case '4':
        go(k); break;
      case '+': case '=':
        testSpeed = constrain(testSpeed + 15, 60, 255);
        Serial.printf("Speed %d\n", testSpeed);
        if (mode != 's') go(mode);
        break;
      case '-': case '_':
        testSpeed = constrain(testSpeed - 15, 60, 255);
        Serial.printf("Speed %d\n", testSpeed);
        if (mode != 's') go(mode);
        break;
      case '?': printHelp(); break;
      default:                                    // s or anything else
        stopHard();
        Serial.println("STOPPED.");
        break;
    }
  }
  rampUpdate();
}