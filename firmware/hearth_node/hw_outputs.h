// hw_outputs.h — servo, LED ring, vibration motors.
// Board-specific bits are inside #if blocks; everything else is shared.
#pragma once
#include <Arduino.h>
#include "board_config.h"

#if HAS_LEDS
#include <Adafruit_NeoPixel.h>
static Adafruit_NeoPixel ring(LED_COUNT, LED_PIN, NEO_GRB + NEO_KHZ800);
#endif

#if HAS_SERVO && !defined(ARDUINO_ARCH_ESP32)
#include <Servo.h>
static Servo servo;
#endif

// ---------------- servo (SG92R, 270 deg, 500-2500 us) ----------------
// The laptop sends a target angle; we slew toward it so the pointer turns
// smoothly (reads as intentional, and avoids current spikes on the power bank).
// After it settles we stop pulsing so it doesn't hum/jitter on the table.
static float servoPos = 135, servoTarget = 135;
static uint32_t servoSettledAt = 0;
static bool servoActive = false;
// 150 deg/s (12/1): with the servo on its own wall charger and a shared ground,
// the pointer must keep up with the light (a 90 deg turn takes 0.6 s). History:
// on 11/25 a 120 deg/s swing reset the board's USB while the servo shared the
// board's hub, so it ran at 60. Drop this again if a fast swing ever resets the
// board.
const float SERVO_DEG_PER_S = 150;

static void servoWriteUs(int us) {
#if HAS_SERVO
#if defined(ARDUINO_ARCH_ESP32)
  ledcWrite(SERVO_PIN, us <= 0 ? 0 : (uint32_t)((us / 20000.0) * 16383));
#else
  if (us <= 0) servo.detach();
  else { if (!servo.attached()) servo.attach(SERVO_PIN); servo.writeMicroseconds(us); }
#endif
#endif
}

static void servoBegin() {
#if HAS_SERVO && defined(ARDUINO_ARCH_ESP32)
  ledcAttach(SERVO_PIN, 50, 14);
#endif
}

static void servoSet(float deg) {
  // Stay off the mechanical end stops: a stalled servo draws its max current.
  if (deg < SERVO_MIN_DEG) deg = SERVO_MIN_DEG;
  if (deg > SERVO_MAX_DEG) deg = SERVO_MAX_DEG;
  servoTarget = deg;
  servoActive = true;
}

static void servoTick(uint32_t dtMs) {
  if (!servoActive) return;
  float step = SERVO_DEG_PER_S * dtMs / 1000.0f;
  float d = servoTarget - servoPos;
  if (d > step) d = step;
  if (d < -step) d = -step;
  servoPos += d;
  servoWriteUs(500 + (int)(servoPos / 270.0f * 2000));
  if (servoPos == servoTarget) {
    if (!servoSettledAt) servoSettledAt = millis();
    else if (millis() - servoSettledAt > 800) { servoWriteUs(0); servoActive = false; servoSettledAt = 0; }
  } else {
    servoSettledAt = 0;
  }
}

// ---------------- LED ring: laptop sends whole frames ----------------
// All animation lives on the laptop (easier to iterate, same on any board).
// If frames stop arriving for 3 s (laptop crashed / cable pulled) we fall
// back to a dim amber "idle" glow so the centerpiece never looks dead.
static uint32_t lastFrameMs = 0;

static void ledsBegin() {
#if HAS_LEDS
  ring.begin();
  ring.setBrightness(LED_MAX_BRIGHTNESS);
  ring.clear();
  ring.show();
#endif
}

static int hexNib(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'a' && c <= 'f') return c - 'a' + 10;
  if (c >= 'A' && c <= 'F') return c - 'A' + 10;
  return -1;
}

// "F rrggbb rrggbb ..." packed with no spaces: 6*LED_COUNT hex chars
static bool ledsFrame(const char* hex) {
#if HAS_LEDS
  for (int i = 0; i < LED_COUNT; i++) {
    int v[6];
    for (int k = 0; k < 6; k++) { v[k] = hexNib(hex[i * 6 + k]); if (v[k] < 0) return false; }
    ring.setPixelColor(i, ring.Color(v[0] * 16 + v[1], v[2] * 16 + v[3], v[4] * 16 + v[5]));
  }
  ring.show();
#endif
  lastFrameMs = millis();
  return true;
}

static void ledsTick() {
#if HAS_LEDS
  static uint32_t lastIdle = 0;
  if (millis() - lastFrameMs > 3000 && millis() - lastIdle > 50) {
    lastIdle = millis();
    float b = 0.5f + 0.5f * sinf(millis() / 900.0f);
    for (int i = 0; i < LED_COUNT; i++) ring.setPixelColor(i, ring.Color(40 * b + 10, 18 * b + 4, 0));
    ring.show();
  }
#endif
}

// ---------------- vibration: "V seat pulses" ----------------
// Private wrap-up cue: N pulses of 180 ms on / 180 ms off in one pad.
static int vibePulsesLeft[4] = {0, 0, 0, 0};
static uint32_t vibeNextMs[4] = {0, 0, 0, 0};
static bool vibeOnNow[4] = {false, false, false, false};

static void vibeBegin() {
  for (int i = 0; i < NUM_VIBES; i++) { pinMode(VIBE_PINS[i], OUTPUT); analogWrite(VIBE_PINS[i], 0); }
}

static void vibeStart(int seat, int pulses) {
  if (seat < 0 || seat >= NUM_VIBES) return;
  vibePulsesLeft[seat] = pulses > 6 ? 6 : pulses;
  vibeNextMs[seat] = millis();
}

static void vibeTick() {
  uint32_t now = millis();
  for (int i = 0; i < NUM_VIBES; i++) {
    if (now < vibeNextMs[i]) continue;
    if (vibeOnNow[i]) {
      analogWrite(VIBE_PINS[i], 0); vibeOnNow[i] = false; vibeNextMs[i] = now + 180;
    } else if (vibePulsesLeft[i] > 0) {
      analogWrite(VIBE_PINS[i], VIBE_DUTY); vibeOnNow[i] = true; vibePulsesLeft[i]--; vibeNextMs[i] = now + 180;
    }
  }
}
