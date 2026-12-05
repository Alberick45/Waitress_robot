// ESP32 + 2x BTS7960 + 4 TT gear motors (differential / tank drive test)
// Each module drives one SIDE: its two motors are wired in parallel on M+/M-.
// Left module : GPIO25 -> RPWM, GPIO26 -> LPWM  (front-left + rear-left)
// Right module: GPIO21 -> RPWM, GPIO22 -> LPWM  (front-right + rear-right)
// If one wheel spins against its partner, swap that motor's two wires.
// Shared      : GPIO27 -> R_EN + L_EN of BOTH modules, 3V3 -> VCC, common GND
//
// NOTE: GPIO21/22 are the ESP32's default I2C pins (MPU6050). Fine for this
// test, but the main firmware will need the right motor moved elsewhere.

const int L_RPWM = 25;
const int L_LPWM = 26;
const int R_RPWM = 21;
const int R_LPWM = 22;
const int EN_PIN = 27;

const int PWM_FREQ = 20000;  // 20 kHz
const int PWM_RES  = 8;      // 0..255
const int MAX_DUTY = 200;    // about 78%, protects motors on a 6V supply
const int TEST_SPEED = 150;  // speed used in the movement tests

int nextChannel = 0;
int channelOf[40];  // pin -> LEDC channel (needed for core 2.x)

void pwmSetup(int pin) {
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcAttach(pin, PWM_FREQ, PWM_RES);
#else
  ledcSetup(nextChannel, PWM_FREQ, PWM_RES);
  ledcAttachPin(pin, nextChannel);
  channelOf[pin] = nextChannel;
  nextChannel++;
#endif
}

void pwmWrite(int pin, int duty) {
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcWrite(pin, duty);
#else
  ledcWrite(channelOf[pin], duty);
#endif
}

// speed: -MAX_DUTY..+MAX_DUTY (positive = forward, negative = reverse)
void setMotor(int rpwmPin, int lpwmPin, int speed) {
  speed = constrain(speed, -MAX_DUTY, MAX_DUTY);
  if (speed >= 0) {
    pwmWrite(lpwmPin, 0);
    pwmWrite(rpwmPin, speed);
  } else {
    pwmWrite(rpwmPin, 0);
    pwmWrite(lpwmPin, -speed);
  }
}

void drive(int leftSpeed, int rightSpeed) {
  setMotor(L_RPWM, L_LPWM, leftSpeed);
  setMotor(R_RPWM, R_LPWM, rightSpeed);
}

void stopAll() {
  drive(0, 0);
}

void step(const char *name, int left, int right, int ms) {
  Serial.print(name);
  Serial.print("  (L=");
  Serial.print(left);
  Serial.print(", R=");
  Serial.print(right);
  Serial.println(")");
  drive(left, right);
  delay(ms);
  stopAll();
  delay(1000);
}

void setup() {
  Serial.begin(115200);
  pinMode(EN_PIN, OUTPUT);
  digitalWrite(EN_PIN, LOW);  // keep drivers disabled during setup
  pwmSetup(L_RPWM);
  pwmSetup(L_LPWM);
  pwmSetup(R_RPWM);
  pwmSetup(R_LPWM);
  stopAll();
  delay(500);
  digitalWrite(EN_PIN, HIGH);  // enable both drivers
  Serial.println("Two-motor test starting in 3 s...");
  delay(3000);
}

void loop() {
  // Test each motor alone first, so you can check wiring and direction
  //step("LEFT motor only, forward", TEST_SPEED, 0, 2000);
  //step("RIGHT motor only, forward", 0, TEST_SPEED, 2000);

  // Then both together
  step("Both forward", TEST_SPEED, TEST_SPEED, 2500);
  step("Both reverse", -TEST_SPEED, -TEST_SPEED, 2500);

  // Steering
  //step("Gentle turn right (left faster)", TEST_SPEED, TEST_SPEED / 2, 2500);
  //step("Gentle turn left (right faster)", TEST_SPEED / 2, TEST_SPEED, 2500);
  //step("Spin right in place", TEST_SPEED, -TEST_SPEED, 2000);
  //step("Spin left in place", -TEST_SPEED, TEST_SPEED, 2000);

  Serial.println("Cycle done, pausing 5 s");
  delay(5000);
}
