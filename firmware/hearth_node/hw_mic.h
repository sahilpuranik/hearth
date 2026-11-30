// hw_mic.h — INMP441 I2S microphone -> loudness level (dBFS) every 100 ms.
// We only ever send a level, never audio: the laptop uses it to confirm
// "someone is speaking" and to estimate group energy. No speech content
// leaves the table (privacy + it would be useless in a loud room anyway).
//
// INMP441 wiring: VDD 3.3V, GND, L/R -> GND (left channel), SCK/WS/SD per
// board_config.h.
#pragma once
#include <Arduino.h>
#include <math.h>
#include "board_config.h"

#if HAS_MIC
#if defined(ARDUINO_ARCH_ESP32)
#include <ESP_I2S.h>
static I2SClass i2s;
#else
#include <I2S.h>
#endif
#endif

static double micSumSq = 0;
static uint32_t micN = 0;
static bool micOk = false;

static bool micBegin() {
#if HAS_MIC
#if defined(ARDUINO_ARCH_ESP32)
  i2s.setPins(MIC_SCK, MIC_WS, -1, MIC_SD);
  micOk = i2s.begin(I2S_MODE_STD, 16000, I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_MONO, I2S_STD_SLOT_LEFT);
#else
  micOk = I2S.begin(I2S_PHILIPS_MODE, 16000, 32);
#endif
#endif
  return micOk;
}

// Drain available samples into the running RMS accumulator. Call often.
static void micPoll() {
#if HAS_MIC
  if (!micOk) return;
#if defined(ARDUINO_ARCH_ESP32)
  int32_t buf[128];
  size_t n = i2s.readBytes((char*)buf, sizeof(buf)) / 4;
  for (size_t i = 0; i < n; i++) { double s = (buf[i] >> 8) / 8388608.0; micSumSq += s * s; micN++; }
#else
  // SAMD21 has no FPU: per-sample double math (~30 us x 32k samples/s) ate
  // the whole CPU, the loop fell behind the I2S DMA and the library stalled
  // for good (bench 11/29: mic silent with pads on, fine with pads off).
  // Read whole blocks and square in integers; one double add per block.
  int32_t buf[128];
  int n;
  while ((n = I2S.available()) > 0) {
    if (n > (int)sizeof(buf)) n = sizeof(buf);
    n = I2S.read(buf, n) / 4;
    int64_t acc = 0;
    for (int i = 0; i < n; i++) { int32_t v = buf[i] >> 16; acc += (int64_t)v * v; }
    micSumSq += (double)acc / (32768.0 * 32768.0);
    micN += n;
  }
#endif
#endif
}

// Returns level in tenths of dBFS (e.g. -423 = -42.3 dBFS), or 1 if no data.
static int micTakeLevel() {
  if (micN == 0) return 1;
  double rms = sqrt(micSumSq / micN);
  micSumSq = 0; micN = 0;
  double db = 20.0 * log10(rms + 1e-9);
  return (int)(db * 10);
}
