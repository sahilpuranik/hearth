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
//
// Three-pad bench (11/25): after a release dip these pads RECOVER SLOWLY,
// climbing 400-500 counts over seconds, and one pad settled ~350 higher after
// a press than before it. The old rules read the slow climb as a hand and,
// with the baseline frozen while ON, the pad stayed stuck ON. So:
//   - ON needs a FAST rise (>= riseDelta within riseWindowMs). Hands land in
//     ~100 ms; recovery creep does not.
//   - While idle, a reading above the learn band that is NOT a fast rise is
//     recovery: the baseline follows it (recoverTauMs).
//   - At ON the baseline is re-anchored to the pre-press level.
//   - While ON, a fast drop of >= riseDelta that lands below the ON line also
//     releases (pad settled higher than its old baseline).
// Regression tests 10-12 cover it.
#pragma once
#include <stdint.h>

struct PadConfig {
  int onDelta = 400;            // ADC counts above baseline to count as a hand
  int offDelta = 250;           // must drop below this to release
  uint32_t onHoldMs = 60;       // must stay above onDelta this long -> ON
  uint32_t offHoldMs = 150;
  uint32_t settleMs = 1500;
  int adcMax = 4095;            // a firm hand saturates here
  int minDelta = 150;           // ON/rise thresholds never go below this (noise ~100 p-p)     // after OFF: learn the new rest level, re-ON only near press level     // must stay below offDelta this long -> OFF
  float filterAlpha = 0.35f;    // EMA on raw samples (sampled every ~10 ms)
  float driftTauMs = 8000.0f;   // baseline creep time constant while idle
  int learnBand = 200;          // only creep when within this band of baseline
  float dropTauMs = 1500.0f;    // follow-down time constant when reading < baseline
  int glitchFloor = 600;        // readings below this are contact glitches: don't learn
  int riseDelta = 300;          // a hand must change the reading this much...
  uint32_t riseWindowMs = 500;  // ...within this window (touch or release edge)
  float recoverTauMs = 2000.0f; // follow slow upward recovery while idle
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
      push(nowMs);
      return NONE;
    }
    uint32_t dt = nowMs - lastMs_;
    lastMs_ = nowMs;
    raw_ = raw;
    filt_ += cfg_.filterAlpha * ((float)raw - filt_);
    float lo, hi;
    recentRange(nowMs, lo, hi);  // over the window BEFORE this sample
    push(nowMs);
    float delta = filt_ - baseline_;

    if (!on_) {
      // Nano 11/28: velostat stays compressed after a press and the pad rests
      // ~1700 above its pre-touch level. Right after a release, follow that
      // rest level up, and only accept a new ON if the reading returns to near
      // the level the hand produced.
      if (nowMs < settleUntil_ && filt_ < pressLevel_ - cfg_.riseDelta) {
        bool steady = n_ > 1 && hi - lo < cfg_.riseDelta / 2;
        if (steady && filt_ > baseline_) baseline_ = filt_;   // learn the new rest level
        if (filt_ - lo >= cfg_.riseDelta / 2 && settleUntil_ < nowMs + 300)
          settleUntil_ = nowMs + 300;                         // still climbing back: keep waiting
        pending_ = false;
        return NONE;
      }
      // When the rest level sits near the top (Nano, after a press), a hand can
      // only add the remaining headroom: scale the ON thresholds to it.
      float head = cfg_.adcMax - baseline_;
      float onD = cfg_.onDelta, riseD = cfg_.riseDelta;
      if (onD > 0.6f * head) onD = 0.6f * head;
      if (riseD > 0.5f * head) riseD = 0.5f * head;
      if (onD < cfg_.minDelta) onD = cfg_.minDelta;
      if (riseD < cfg_.minDelta) riseD = cfg_.minDelta;
      bool fastRise = filt_ - lo >= riseD;
      if (!pending_ && filt_ >= cfg_.glitchFloor) {  // learn only from plausible, idle readings
        float tau = delta < 0 ? cfg_.dropTauMs
                  : delta < cfg_.learnBand ? cfg_.driftTauMs
                  : fastRise ? 0 : cfg_.recoverTauMs;
        if (tau > 0) {
          float k = (float)dt / tau;
          if (k > 1) k = 1;
          baseline_ += k * (filt_ - baseline_);
          delta = filt_ - baseline_;
        }
      }
      if (delta > onD && (pending_ || fastRise)) {
        if (!pending_) { pending_ = true; pendingSince_ = nowMs; preLevel_ = lo; }
        if (nowMs - pendingSince_ >= cfg_.onHoldMs) {
          on_ = true; pending_ = false; onSince_ = pendingSince_; pressPeak_ = filt_;
          if (preLevel_ > baseline_ && preLevel_ >= cfg_.glitchFloor) baseline_ = preLevel_;
          return ON;
        }
      } else {
        pending_ = false;
      }
    } else {
      if (filt_ > pressPeak_) pressPeak_ = filt_;
      bool fastFall = hi - filt_ >= cfg_.riseDelta;   // fast drop from the press level
      if (delta < cfg_.offDelta || fastFall) {
        if (!pending_) { pending_ = true; pendingSince_ = nowMs; }
        if (nowMs - pendingSince_ >= cfg_.offHoldMs) {
          on_ = false; pending_ = false;
          settleUntil_ = nowMs + cfg_.settleMs;
          pressLevel_ = pressPeak_;
          return OFF;
        }
      } else {
        pending_ = false;
      }
    }
    return NONE;
  }

  // Force re-learning the baseline from the current reading (laptop "C" cmd).
  void recalibrate() { baseline_ = filt_; on_ = false; pending_ = false; n_ = 0; settleUntil_ = 0; }

  bool isOn() const { return on_; }
  int raw() const { return raw_; }
  int filtered() const { return (int)filt_; }
  int baseline() const { return (int)baseline_; }
  uint32_t onSince() const { return onSince_; }

 private:
  // Short history of filtered readings for edge (rise/fall) detection.
  static const int HIST = 64;  // >= riseWindowMs / sample period (10 ms)
  float hist_[HIST];
  uint32_t histMs_[HIST];
  int head_ = 0, n_ = 0;
  void push(uint32_t nowMs) {
    hist_[head_] = filt_; histMs_[head_] = nowMs;
    head_ = (head_ + 1) % HIST;
    if (n_ < HIST) n_++;
  }
  void recentRange(uint32_t nowMs, float& lo, float& hi) const {
    lo = hi = filt_;
    for (int i = 0; i < n_; i++) {
      int j = (head_ - 1 - i + HIST) % HIST;
      if (nowMs - histMs_[j] > cfg_.riseWindowMs) break;
      if (hist_[j] < lo) lo = hist_[j];
      if (hist_[j] > hi) hi = hist_[j];
    }
  }

  PadConfig cfg_;
  float preLevel_ = 0;
  float pressLevel_ = 0, pressPeak_ = 0;
  bool started_ = false, on_ = false, pending_ = false;
  float filt_ = 0, baseline_ = 0;
  int raw_ = 0;
  uint32_t lastMs_ = 0, pendingSince_ = 0, onSince_ = 0, settleUntil_ = 0;
};
