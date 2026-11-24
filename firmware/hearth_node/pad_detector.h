// pad_detector.h — turns raw velostat-pad ADC readings into clean
// "hand on" / "hand off" events.
//
// Pure C++ (no Arduino calls) so it compiles on the laptop and is unit-tested
// in firmware/tests/. Do not add hardware calls here.
//
// Measured on the first pad (12-bit ADC, 1k pulldown, 3.3V):
//   rest        ~1750, drifts +/-100
//   hand rest   ~2350-2700   (+600..+900 over rest)  <- the signal we care about
//   press       3000-4095
// So: ON at +400 over baseline (well above drift, well below a resting hand),
//     OFF at +250 (hysteresis so a shifting hand doesn't flicker).
//
// Baseline is learned, not hard-coded, because each pad and each day differs:
//   - At boot it takes the first reading.
//   - While OFF and the reading is near baseline, it creeps toward the
//     reading slowly (tracks drift).
//   - If the reading stays BELOW baseline it follows down (tau ~1.5 s). This
//     fixes the "hand was on the pad at boot" case: baseline starts too high
//     and settles to the true rest value within a few seconds of lifting.
//   - Readings below glitchFloor are ignored for learning. Real pad (11/24):
//     wiggling a hand briefly broke contact (reading ~14) and releases
//     undershoot to ~1100 for ~0.5 s. A fast-follow baseline chased those
//     dips to ~350 and the pad got stuck ON. Regression tests 8 and 9 cover it.
#pragma once
#include <stdint.h>

struct PadConfig {
  int onDelta = 400;            // ADC counts above baseline to count as a hand
  int offDelta = 250;           // must drop below this to release
  uint32_t onHoldMs = 60;       // must stay above onDelta this long -> ON
  uint32_t offHoldMs = 150;     // must stay below offDelta this long -> OFF
  float filterAlpha = 0.35f;    // EMA on raw samples (sampled every ~10 ms)
  float driftTauMs = 8000.0f;   // baseline creep time constant while idle
  int learnBand = 200;          // only creep when within this band of baseline
  float dropTauMs = 1500.0f;    // follow-down time constant when reading < baseline
  int glitchFloor = 600;        // readings below this are contact glitches: don't learn
};

class PadDetector {
 public:
  enum Event { NONE = 0, ON = 1, OFF = -1 };

  explicit PadDetector(const PadConfig& c = PadConfig()) : cfg_(c) {}

  // Feed one raw sample. Returns ON/OFF on a state change, else NONE.
  int update(int raw, uint32_t nowMs) {
    if (!started_) {
      filt_ = baseline_ = (float)raw;
      lastMs_ = nowMs;
      started_ = true;
      return NONE;
    }
    uint32_t dt = nowMs - lastMs_;
    lastMs_ = nowMs;
    raw_ = raw;
    filt_ += cfg_.filterAlpha * ((float)raw - filt_);
    float delta = filt_ - baseline_;

    if (!on_) {
      if (filt_ >= cfg_.glitchFloor) {  // learn baseline only from plausible readings
        float tau = delta < 0 ? cfg_.dropTauMs : (delta < cfg_.learnBand ? cfg_.driftTauMs : 0);
        if (tau > 0) {
          float k = (float)dt / tau;
          if (k > 1) k = 1;
          baseline_ += k * (filt_ - baseline_);
        }
      }
      if (delta > cfg_.onDelta) {
        if (!pending_) { pending_ = true; pendingSince_ = nowMs; }
        if (nowMs - pendingSince_ >= cfg_.onHoldMs) {
          on_ = true; pending_ = false; onSince_ = pendingSince_;
          return ON;
        }
      } else {
        pending_ = false;
      }
    } else {
      if (delta < cfg_.offDelta) {
        if (!pending_) { pending_ = true; pendingSince_ = nowMs; }
        if (nowMs - pendingSince_ >= cfg_.offHoldMs) {
          on_ = false; pending_ = false;
          return OFF;
        }
      } else {
        pending_ = false;
      }
    }
    return NONE;
  }

  // Force re-learning the baseline from the current reading (laptop "C" cmd).
  void recalibrate() { baseline_ = filt_; on_ = false; pending_ = false; }

  bool isOn() const { return on_; }
  int raw() const { return raw_; }
  int filtered() const { return (int)filt_; }
  int baseline() const { return (int)baseline_; }
  uint32_t onSince() const { return onSince_; }

 private:
  PadConfig cfg_;
  bool started_ = false, on_ = false, pending_ = false;
  float filt_ = 0, baseline_ = 0;
  int raw_ = 0;
  uint32_t lastMs_ = 0, pendingSince_ = 0, onSince_ = 0;
};
