// Connect speaker: + to pin 8, - to GND (add a 100-220 ohm resistor in series if it's a piezo buzzer)

#define SPEAKER_PIN 8

// Simple melody: notes of "Twinkle Twinkle Little Star" (first line)
int melody[] = {
  262, 262, 392, 392, 440, 440, 392,  // C C G G A A G
  349, 349, 330, 330, 294, 294, 262   // F F E E D D C
};

int noteDurations[] = {
  400, 400, 400, 400, 400, 400, 800,
  400, 400, 400, 400, 400, 400, 800
};

int numNotes = sizeof(melody) / sizeof(melody[0]);

void setup() {
  pinMode(SPEAKER_PIN, OUTPUT);
}

void loop() {
  for (int i = 0; i < numNotes; i++) {
    tone(SPEAKER_PIN, melody[i], noteDurations[i]);
    delay(noteDurations[i] * 1.3);  // pause between notes
    noTone(SPEAKER_PIN);
  }

  delay(2000); // pause before repeating
}