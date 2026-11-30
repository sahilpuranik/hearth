// Host-side tests for pad_detector.h using synthetic traces built from the
// measured numbers. Run: make -C firmware/tests   (or ./firmware/tests/run.sh)
// Optional: pass a CSV of "ms,raw" lines (e.g. captured with tools/capture.py
// --raw) to replay a real recording and print the events.
#include "../hearth_node/pad_detector.h"
#include <cstdio>
#include <cstdlib>
#include <cmath>
#include <vector>
#include <string>

static int failures = 0;
#define CHECK(cond, msg) do { if (!(cond)) { std::printf("FAIL: %s\n", msg); failures++; } \
                              else std::printf("ok:   %s\n", msg); } while (0)

struct Ev { uint32_t t; int e; };

// raw(t) generator -> events
template <typename F>
std::vector<Ev> run(F raw, uint32_t durMs, PadDetector& d) {
  std::vector<Ev> ev;
  for (uint32_t t = 0; t <= durMs; t += 10) {
    int e = d.update(raw(t), t);
    if (e) ev.push_back({t, e});
  }
  return ev;
}

static double noise() { return ((std::rand() % 2001) - 1000) / 1000.0; }  // -1..1

int main(int argc, char** argv) {
  std::srand(42);

  if (argc > 1) {  // replay mode
    FILE* f = std::fopen(argv[1], "r");
    if (!f) { std::perror(argv[1]); return 2; }
    // CSV lines: ms,raw  (tools/capture.py --csv writes this)
    PadDetector d; unsigned ms; int raw; int n = 0;
    while (std::fscanf(f, "%u,%d%*[^\n]", &ms, &raw) == 2) {
      int e = d.update(raw, ms); n++;
      if (e) std::printf("%8u ms  %s  (raw=%d base=%d)\n", ms, e > 0 ? "ON " : "OFF", raw, d.baseline());
    }
    std::printf("%d samples\n", n);
    return 0;
  }

  {  // 1. rest with noise and slow drift: no events for 5 minutes
    PadDetector d;
    auto ev = run([](uint32_t t) { return (int)(1750 + 100 * std::sin(t / 40000.0) + 40 * noise()); }, 300000, d);
    CHECK(ev.empty(), "rest + drift (+/-100) + noise: no false events in 5 min");
  }
  {  // 2. resting hand (+600) for 3s -> exactly one ON then one OFF
    PadDetector d;
    auto ev = run([](uint32_t t) { return (int)((t > 2000 && t < 5000 ? 2350 : 1750) + 60 * noise()); }, 7000, d);
    CHECK(ev.size() == 2 && ev[0].e == 1 && ev[1].e == -1, "resting hand (+600): one ON, one OFF");
    if (ev.size() == 2) {
      CHECK(ev[0].t - 2000 <= 150, "ON latency <= 150 ms");
      CHECK(ev[1].t - 5000 <= 300, "OFF latency <= 300 ms");
    }
  }
  {  // 3. hand shifting: dips toward +300 briefly while resting -> no flicker
    PadDetector d;
    auto ev = run([](uint32_t t) {
      if (t < 1000 || t > 9000) return (int)(1750 + 40 * noise());
      bool dip = (t / 700) % 3 == 0 && (t % 700) < 80;  // 80 ms dips
      return (int)((dip ? 2050 : 2500) + 80 * noise());
    }, 10000, d);
    CHECK(ev.size() == 2, "shifting hand with brief dips: no flicker");
  }
  {  // 4. hand already on pad at boot -> no ON at boot; after lift, next touch detected
    PadDetector d;
    auto ev = run([](uint32_t t) {
      if (t < 3000) return 2500;                 // hand on at power-up
      if (t < 6000) return 1750;                 // lifts
      if (t < 8000) return 2400;                 // touches again
      return 1750;
    }, 10000, d);
    bool sawOn = false;
    for (auto& e : ev) if (e.e == 1 && e.t >= 6000 && e.t < 6300) sawOn = true;
    CHECK(sawOn, "hand on at boot: baseline recovers, later touch detected");
  }
  {  // 5. long rest (5 min hand on) stays ON — baseline must not absorb the hand
    PadDetector d;
    auto ev = run([](uint32_t t) { return (int)((t > 1000 && t < 301000 ? 2400 : 1750) + 50 * noise()); }, 302000, d);
    CHECK(ev.size() == 2 && ev[1].t > 300000, "5-minute resting hand stays ON");
  }
  {  // 6. saturation (firm press 4095) and quick taps
    PadDetector d;
    auto ev = run([](uint32_t t) { return (t % 1000) >= 500 && (t % 1000) < 800 ? 4095 : 1750; }, 5000, d);
    CHECK(ev.size() == 10, "5 firm 300 ms taps -> 5 ON + 5 OFF");
  }
  {  // 7. 30 ms spike (electrical glitch) ignored
    PadDetector d;
    auto ev = run([](uint32_t t) { return (t >= 1000 && t < 1030) ? 3500 : 1750; }, 3000, d);
    CHECK(ev.empty(), "30 ms glitch ignored");
  }
  {  // 8. REAL-PAD regression: release undershoot (~1100 for 0.5 s, slow recovery)
    PadDetector d;
    auto ev = run([](uint32_t t) {
      if (t < 2000) return 1700;
      if (t < 4000) return 4094;                            // firm press
      if (t < 4500) return 1100;                            // undershoot
      if (t < 8000) return (int)(1450 + (t - 4500) * 0.07); // creeps back to ~1700
      if (t < 10000) return 1700;
      if (t < 12000) return 2600;                           // next resting hand
      return 1700;
    }, 14000, d);
    CHECK(ev.size() == 4 && ev[3].e == -1, "release undershoot: next touch ON and OFF both detected");
  }
  {  // 9. REAL-PAD regression: contact glitch to ~14 while wiggling must not poison baseline
    PadDetector d;
    auto ev = run([](uint32_t t) {
      if (t < 2000) return 1700;
      if (t < 6000) return ((t / 400) % 2) ? 4094 : 14;     // wiggle: contact flapping
      if (t < 9000) return 1700;                            // hand gone
      if (t < 11000) return 2500;
      return 1700;
    }, 13000, d);
    CHECK(!ev.empty() && ev.back().e == -1 && d.baseline() > 1500, "contact glitches: ends OFF, baseline stays sane");
    bool sawLate = false;
    for (auto& e : ev) if (e.e == 1 && e.t >= 9000 && e.t < 9300) sawLate = true;
    CHECK(sawLate, "contact glitches: later resting hand still detected");
  }
  {  // 10. BENCH 11/25: release dip, then slow recovery climbing +500 over 3 s.
     //     Old detector read the climb as a hand and stuck ON (yellow/white pad).
    PadDetector d;
    auto ev = run([](uint32_t t) {
      if (t < 2000) return (int)(2820 + 30 * noise());
      if (t < 4000) return 4094;                                         // press
      if (t < 4600) return (int)(2300 + 30 * noise());                   // release dip
      if (t < 7600) return (int)(2300 + (t - 4600) * 0.22 + 30 * noise()); // climbs to ~2960
      if (t < 12000) return (int)(2970 + 30 * noise());
      if (t < 14000) return 4094;                                        // next press
      return (int)(2970 + 30 * noise());
    }, 17000, d);
    CHECK(ev.size() == 4 && ev[1].e == -1 && ev[1].t < 4500, "slow recovery: no false ON after release");
    CHECK(ev.size() == 4 && ev[2].e == 1 && ev[2].t >= 12000 && ev[2].t < 12200 && ev[3].e == -1,
          "slow recovery: next press ON and OFF");
  }
  {  // 11. BENCH 11/25: pad settles ~350 higher after a press than before it
     //     (green/orange). Release must still be seen, with no re-trigger.
    PadDetector d;
    auto ev = run([](uint32_t t) {
      if (t < 2000) return (int)(1250 + 40 * noise());
      if (t < 5000) return 4094;
      return (int)(1600 + 40 * noise());
    }, 15000, d);
    CHECK(ev.size() == 2 && ev[1].e == -1 && ev[1].t < 5400, "post-press rest shift +350: one clean release");
  }
  {  // 12. slow pressure creep (not a hand landing) does not trigger ON
    PadDetector d;
    auto ev = run([](uint32_t t) { return (int)(1700 + (t < 20000 ? t * 0.04 : 800) + 30 * noise()); }, 30000, d);
    CHECK(ev.empty(), "slow +800 creep over 20 s: no ON");
  }
  {  // 13. BENCH 11/28 (Nano, green/orange): rest 1900, press saturates 4095,
     //     release dips then settles ~3650 and creeps down. Two clean presses.
    PadDetector d;
    auto ev = run([](uint32_t t) -> int {
      double n = 30 * noise();
      if (t < 2000) return (int)(1900 + n);
      if (t < 5000) return 4095;
      if (t < 5150) return (int)(1500 + n);
      if (t < 6000) return (int)(1500 + (t - 5150) * 2.5 + n);      // climbs to ~3650
      if (t < 15000) return (int)(3650 - (t - 6000) * 0.025 + n);  // creeps to ~3425
      if (t < 17000) return 4095;
      return (int)(3500 + n);
    }, 25000, d);
    CHECK(ev.size() == 4 && ev[0].e == 1 && ev[1].e == -1 && ev[2].e == 1 && ev[3].e == -1
          && ev[1].t < 5400 && ev[2].t > 15000 && ev[3].t < 17400,
          "Nano: release to an elevated rest level, then a second press");
  }
  {  // 14. Nano: taps one per second from an elevated rest level
    PadDetector d;
    auto ev = run([](uint32_t t) -> int {
      if (t < 3000) return (int)(3500 + 30 * noise());
      return (t % 1000) < 350 ? 4095 : (int)(3500 + 30 * noise());
    }, 8000, d);
    int ons = 0; for (auto& e : ev) ons += e.e == 1;
    CHECK(ons == 5, "Nano: five taps from rest ~3500 -> five ONs");
  }
  {  // 15. Nano: rest ~3700 leaves ~400 headroom; a press must still register
    PadDetector d;
    auto ev = run([](uint32_t t) -> int {
      if (t < 4000) return (int)(3700 + 30 * noise());
      if (t < 6000) return 4095;
      return (int)(3700 + 30 * noise());
    }, 10000, d);
    CHECK(ev.size() == 2 && ev[0].e == 1 && ev[1].e == -1, "Nano: press from rest 3700 (low headroom) -> ON, OFF");
  }
  std::printf(failures ? "\n%d FAILED\n" : "\nall passed\n", failures);
  return failures ? 1 : 0;
}
