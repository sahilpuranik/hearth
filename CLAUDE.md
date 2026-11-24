# HEARTH — project context for agents and teammates

ECE/CS M119 course project. Team: Sahil Puranik (lead), Naren Sathishkumar, Samanyu Singh.
**Live demo Wed 12/2/2026**, plus a 1-minute demo video due before class. Peers grade:
multimodal input, multimodal output, intelligence, beyond-screen value,
usefulness, **robustness** (loud, crowded "mingle" room: matters more than
features), and novelty.

## Handoff for future sessions (November 24)

Start with the README rehearsal. The December 2 demo is a three-seat icebreaker.
People hold their seat pads while speaking. After two seats take adjacent turns,
the centerpiece offers the third seat a brief invitation. A pass is ordinary.
Describe observed handoffs. Timing alone cannot tell whether a person listened,
interrupted, agreed, or wanted a turn.

The default app uses `laptop/hearth/handoff.py`. It works offline and consults
fresh mic energy only to defer an invitation briefly. Button 0 or **New group**
starts another trio. The browser is the operator console. The experimental
policy and dashboard metrics are available for comparison via `--experimental`.

**Bench status:** one ESP32 pad has real traces. Other inputs and all physical
outputs are disabled in the checked-in config. The required Nano pin map has
compile evidence only. Enable parts after testing the actual wiring. Record the
board, seat, test and result here when that status changes.

**Next team session:** first run two different pairings with simulated seats,
then try the same interaction with strangers. Check whether an invitation makes
space, whether a pass feels natural, and whether the next trio starts fresh.
Split bench work across pads/Nano, pointer/ring, and software/playtesting.
Test touch, sound and both physical outputs together on the Nano in room noise.
Confirm whether grading requires a tactile output alongside visual movement and
light; the existing motor test in docs/WIRING.md covers pad interference.
Freeze and film by December 1. The November 9 design in docs/superpowers/specs
is historical. Revisit extra goals or cloud prompts after the core loop works.

## Architecture (decided)
```
pads/mic/buttons -> [board: firmware/hearth_node]  --USB serial, line protocol-->  [laptop: laptop/hearth]
servo/LEDs/motors <-                                <--S/F/V commands--             engine -> policy -> prompts -> dashboard
```
- **The board is dumb I/O; the laptop is the brain.** Firmware only debounces
  sensors into events and executes output commands. All logic is Python, unit-
  tested, and identical whatever board we use. LED animation is rendered on the
  laptop and sent as whole frames (`F` + 72 hex chars, about 12/s).
- **USB serial, no WiFi.** It works in a crowded RF room, keeps ESP32 ADC2
  pins usable, and has no network dependency except the optional LLM call.
- **Board specifics live only in `firmware/hearth_node/board_config.h`** (pins,
  feature flags) plus small `#if` blocks in `hw_outputs.h` / `hw_mic.h`. Both
  `esp32:esp32:esp32wrover` and `arduino:samd:nano_33_iot` compile with every
  feature on. Nano pins aren't hardware-tested yet.
- Protocol: see the header comment of `firmware/hearth_node/hearth_node.ino`.

## Key design decisions (and why)
1. **Pad detection** (`pad_detector.h`, pure C++, host-tested): learned baseline,
   ON at +400 for 60 ms, OFF below +250 for 150 ms. The baseline creeps with drift,
   follows sustained dips down slowly (tau 1.5 s), and **ignores readings < 600**.
   Real-pad finding (11/24): releases undershoot to about 1100, and a wiggling hand
   briefly loses contact (reading about 14). A fast-follow baseline got poisoned and
   the pad stuck ON. Regression tests 8–9 cover this.
2. **Floor = the most recent hand placement, while it stays down.** It never
   reverts to someone whose hand was already resting (people forget to lift).
3. **Regrab:** the same seat lifting and re-placing within 1.5 s, with nobody else in
   between, is one continuous turn. Real fidgeting lifted the hand 0.3–1 s at a time.
   Firmware reports raw truth; the engine absorbs it.
4. **Turn** counts after 1.2 s of holding. **Response** = a counted turn by B
   starting ≤ 5 s after A's counted turn ended (or overlapping it): edge A→B.
   Otherwise A's turn was **unanswered**.
5. **Unheard score** = 0.4·(below fair talk share) + 0.4·(low response rate)
   + 0.2·(time since last turn, capped at 90 s).
6. **Mic is secondary.** In a loud room it can't attribute speech. It tracks a
   rolling noise floor and reports "speaking" at 6 dB above it.
   `require_speech` (silent holds don't count) defaults to off.
7. **Experimental policy:** 25 s warmup, 25 s cooldown between nudges, 60 s before the same
   person is targeted again. Wrap-up buzz when a turn exceeds
   max(goal base 30–40 s, 2.5 × the group's median turn), capped at 90 s.
   Thompson sampling over Beta(success, fail) per (goal, intervention), persisted
   to `data/policy_state.json`.
8. **Experimental prompts:** Claude (`claude-opus-5-5`, effort low, server-side refusal
   fallback, 4 s hard timeout, no retries). Any failure, slowness, or refusal
   uses the offline bank. **Only names, goal and graph stats are sent, never
   audio or transcripts.** Credentials: `ANTHROPIC_API_KEY` or `ant auth login`.
   Override the model with `HEARTH_MODEL`. Haiku would cut latency if the
   team decides that's worth it.
9. **Crash-proof main loop:** an exception in one tick is printed and skipped.
   The board link auto-reconnects (heartbeat every 1 s, dropped after 4 s
   of silence). The ring falls back to amber breathing if frames stop for 3 s.

## Layout
- `firmware/hearth_node/`: the sketch. `firmware/tests/run.sh [csv]` runs
  host tests or replays a captured trace. `firmware/padtest/` is a raw ADC dump.
- `laptop/hearth/`: `engine.py` (floor/turns/graph), `policy.py` (goals,
  interventions, learning), `prompts.py` (Claude + offline), `board.py`
  (serial), `app.py` (loop + HTTP dashboard), `static/index.html`.
- `laptop/tests/`: `cd laptop && python3 -m unittest discover -s tests`.
- `tools/padcheck.py`: **spoken, graded acceptance test for a pad** (run it for
  every new pad). `tools/capture.py`: non-interactive serial capture/command.
  `tools/simulate.py`: scripted scenarios against the running app.
- `docs/WIRING.md`: ordered hardware steps, each with a minimum test.
- `data/`: captures, session logs (`session_*.jsonl`), learned policy. Git-ignored except fixtures.

## Working rules for agents
- Hardware: port `/dev/cu.wchusbserial210`, FQBN `esp32:esp32:esp32wrover`.
  Don't use `./run.sh` yourself (its monitor never exits). Use
  `arduino-cli compile/upload` + `tools/capture.py`. If the port is "busy", the
  user's serial monitor is open: ask them to close it. If upload hangs at
  "Connecting...", ask them to hold BOOT.
- Opening the port resets the ESP32. Expect boot garbage, then a `HELLO` line.
- Need a physical action? Say exactly what to do, and prefer `tools/padcheck.py`-style
  spoken cues (macOS `say`) so the user isn't racing text on screen.
- Avoid ESP32 GPIO 34–39 for outputs (input-only), 6–11 (flash), 16–17 (PSRAM),
  and 0/2/12/15 (boot straps).
- Keep the laptop runnable with **zero pip installs** (stdlib serial fallback,
  offline prompts). `laptop/.venv` adds `anthropic` + `pyserial`.
