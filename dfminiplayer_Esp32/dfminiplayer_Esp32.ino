#include <HardwareSerial.h>
#include <DFRobotDFPlayerMini.h>

HardwareSerial dfSerial(2);   // UART2
DFRobotDFPlayerMini player;

int vol = 30;   // 0-30, start at max

void printHelp() {
  Serial.println("Commands:");
  Serial.println("  <number>  play that track (e.g. 3)");
  Serial.println("  +  / -    volume up / down");
  Serial.println("  v<0-30>   set volume (e.g. v25)");
  Serial.println("  n / p     next / previous");
  Serial.println("  s / r     stop (pause) / resume");
  Serial.println("  ?         show this help");
}

void setup() {
  Serial.begin(115200);
  dfSerial.begin(9600, SERIAL_8N1, 16, 17);  // RX=16, TX=17

  Serial.println("Starting DFPlayer...");
  if (!player.begin(dfSerial)) {
    Serial.println("Failed. Check wiring and SD card.");
    while (true) delay(100);
  }
  Serial.println("DFPlayer ready");

  player.setTimeOut(500);
  player.EQ(DFPLAYER_EQ_NORMAL);
  player.volume(vol);
  printHelp();
}

void handleCommand(String cmd) {
  cmd.trim();
  if (cmd.length() == 0) return;

  if (isDigit(cmd[0])) {
    int n = cmd.toInt();
    Serial.printf("Playing track %d\n", n);
    player.play(n);
  }
  else if (cmd == "+") {
    vol = min(30, vol + 2);
    player.volume(vol);
    Serial.printf("Volume: %d\n", vol);
  }
  else if (cmd == "-") {
    vol = max(0, vol - 2);
    player.volume(vol);
    Serial.printf("Volume: %d\n", vol);
  }
  else if (cmd[0] == 'v' || cmd[0] == 'V') {
    vol = constrain(cmd.substring(1).toInt(), 0, 30);
    player.volume(vol);
    Serial.printf("Volume: %d\n", vol);
  }
  else if (cmd == "n") { player.next();     Serial.println("Next"); }
  else if (cmd == "p") { player.previous(); Serial.println("Previous"); }
  else if (cmd == "s") { player.pause();    Serial.println("Paused"); }
  else if (cmd == "r") { player.start();    Serial.println("Resumed"); }
  else if (cmd == "?") { printHelp(); }
  else { Serial.println("Unknown command. Type ? for help."); }
}

void loop() {
  if (Serial.available()) {
    String cmd = Serial.readStringUntil('\n');
    handleCommand(cmd);
  }

  if (player.available()) {
    uint8_t type = player.readType();
    if (type == DFPlayerPlayFinished) {
      Serial.printf("Finished track %d\n", player.read());
    } else if (type == DFPlayerError) {
      Serial.printf("Error code: %d\n", player.read());
    }
  }
}