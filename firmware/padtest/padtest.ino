const int pins[] = {32, 33, 34, 35};
void setup() { Serial.begin(115200); analogReadResolution(12); }
void loop() {
  for (int i = 0; i < 4; i++) {
    Serial.print("GPIO"); Serial.print(pins[i]); Serial.print(":");
    Serial.print(analogRead(pins[i])); Serial.print(i < 3 ? "\t" : "\n");
  }
  delay(50);
}
