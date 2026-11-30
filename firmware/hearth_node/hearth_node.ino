// hearth_node — the table centerpiece's I/O node.
//
// The board is deliberately "dumb": it turns sensors into clean events and
// executes output commands. All intelligence lives on the laptop
// (laptop/hearth/). See docs/PROTOCOL.md for the line protocol.
//
// Board -> laptop (115200 baud, one message per line):
//   HELLO hearth fw=<v> board=<name> pads=<n> servo=<0|1> leds=<0|1> vibes=<n> mic=<0|1> buttons=<n>
//   P <seat> <1|0> <ms>         hand placed / lifted on a seat pad
//   B <id> <ms>                 button pressed
//   M <tenths_dBFS> <ms>        mic level every 100 ms
//   R <ms> <raw0> <filt0> <base0> ...  raw pad stream (only after "RAW 1")
//   H <ms>                      heartbeat every 1 s
//   OK <cmd> / ERR <msg>
// Laptop -> board:
//   S <deg>        servo target 0..270
//   F <hex*72>     LED frame, 12 x rrggbb
//   V <seat> <n>   n vibration pulses in that seat's pad
//   C              recalibrate pad baselines (nobody touching!)
//   RAW <0|1>      raw stream off/on (for tuning thresholds)
//   ?              re-send HELLO
#include "board_config.h"
#include "pad_detector.h"
#include "hw_outputs.h"
#include "hw_mic.h"

static PadDetector pads[NUM_PADS > 0 ? NUM_PADS : 1];
static bool rawStream = false;
static char line[200];
static int lineLen = 0;

static bool btnState[2] = {true, true};
static uint32_t btnChangeMs[2] = {0, 0};

static void sendHello() {
  Serial.print("HELLO hearth fw="); Serial.print(FW_VERSION);
  Serial.print(" board="); Serial.print(BOARD_NAME);
  Serial.print(" pads="); Serial.print(NUM_PADS);
  Serial.print(" servo="); Serial.print(HAS_SERVO);
  Serial.print(" leds="); Serial.print(HAS_LEDS);
  Serial.print(" vibes="); Serial.print(NUM_VIBES);
  Serial.print(" mic="); Serial.print(HAS_MIC ? (micOk ? 1 : 0) : 0);
  Serial.print(" buttons="); Serial.println(NUM_BUTTONS);
}

static void handleCommand(char* cmd) {
  if (cmd[0] == 0) return;
  if (cmd[0] == 'S' && cmd[1] == ' ') { servoSet(atof(cmd + 2)); return; }  // hot path, no OK spam
  if (cmd[0] == 'F' && cmd[1] == ' ') { if (!ledsFrame(cmd + 2)) Serial.println("ERR frame"); return; }
  if (cmd[0] == 'V' && cmd[1] == ' ') {
    int seat = 0, n = 2;
    sscanf(cmd + 2, "%d %d", &seat, &n);
    vibeStart(seat, n);
    Serial.print("OK V "); Serial.println(seat);
    return;
  }
  if (cmd[0] == 'C' && cmd[1] == 0) {
    for (int i = 0; i < NUM_PADS; i++) pads[i].recalibrate();
    Serial.println("OK C");
    return;
  }
  if (strncmp(cmd, "RAW ", 4) == 0) { rawStream = cmd[4] == '1'; Serial.println("OK RAW"); return; }
  if (cmd[0] == '?') { sendHello(); return; }
  Serial.print("ERR unknown "); Serial.println(cmd);
}

static void readSerial() {
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\r') continue;
    if (c == '\n') { line[lineLen] = 0; handleCommand(line); lineLen = 0; }
    else if (lineLen < (int)sizeof(line) - 1) line[lineLen++] = c;
    else lineLen = 0;  // overlong garbage: drop it
  }
}

void setup() {
  Serial.begin(115200);
  analogReadResolution(ADC_BITS);
  for (int i = 0; i < NUM_BUTTONS; i++) pinMode(BUTTON_PINS[i], INPUT_PULLUP);
  servoBegin();
  ledsBegin();
  vibeBegin();
  micBegin();
  delay(200);
  sendHello();
}

// Native-USB boards (Nano 33 IoT): printing while no host has the port open
// blocks, and that starved the I2S mic DMA until reset (bench 11/29: mic went
// silent after the port sat closed ~8 s). Only talk while someone listens.
// UART boards (ESP32) always print.
static inline bool hostListening() {
#if defined(ARDUINO_ARCH_SAMD)
  return Serial.dtr();
#else
  return true;
#endif
}

void loop() {
  static uint32_t lastSample = 0, lastBeat = 0, lastMic = 0, lastRaw = 0, lastServo = 0;
  uint32_t now = millis();
  bool out = hostListening();
  readSerial();
  micPoll();

  if (now - lastSample >= 10) {  // 100 Hz pad sampling
    lastSample = now;
    for (int i = 0; i < NUM_PADS; i++) {
      int e = pads[i].update(analogRead(PAD_PINS[i]), now);
      if (e && out) {
        Serial.print("P "); Serial.print(i); Serial.print(e > 0 ? " 1 " : " 0 "); Serial.println(now);
      }
    }
  }
  if (rawStream && out && now - lastRaw >= 50) {
    lastRaw = now;
    Serial.print("R "); Serial.print(now);
    for (int i = 0; i < NUM_PADS; i++) {
      Serial.print(' '); Serial.print(pads[i].raw());
      Serial.print(' '); Serial.print(pads[i].filtered());
      Serial.print(' '); Serial.print(pads[i].baseline());
    }
    Serial.println();
  }
  for (int i = 0; i < NUM_BUTTONS; i++) {  // debounced, active-low
    bool s = digitalRead(BUTTON_PINS[i]);
    if (s != btnState[i] && now - btnChangeMs[i] > 40) {
      btnState[i] = s; btnChangeMs[i] = now;
      if (!s && out) { Serial.print("B "); Serial.print(i); Serial.print(' '); Serial.println(now); }
    }
  }
  if (HAS_MIC && now - lastMic >= 100) {
    lastMic = now;
    int lvl = micTakeLevel();
    if (lvl != 1 && out) { Serial.print("M "); Serial.print(lvl); Serial.print(' '); Serial.println(now); }
  }
  if (now - lastServo >= 20) { servoTick(now - lastServo); lastServo = now; }
  vibeTick();
  ledsTick();
  if (now - lastBeat >= 1000) {
    lastBeat = now;
    if (out) { Serial.print("H "); Serial.println(now); }
  }
}
