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
fresh mic energy only to defer an invitation briefly. Since 11/28 the
invitation adapts:
- **When:** it waits about 1.2× the group's own median answer gap (clamped to
  1–3 s).
- **Who:** it picks the most unheard seat outside the pair. Each pass backs it
  off further: a 15 s cooldown per pass, a higher bar, and at most 3 offers.
- **How:** "point" turns the servo and pulses brightly; "glow" keeps the servo
  centered and pulses softly. Thompson sampling on take/pass chooses between
  them and persists to `data/handoff_state.json`.

`laptop/hearth/advisor.py` asks Claude in the background after each turn for
that seat's style, a console line and a reason. It sends only names and stats,
and the invitation never waits for it; offline or stale advice means local
decisions. The console shows why each offer was made and who decided. Nothing
is spoken, by team decision. Button 0 or **New group**
starts another trio. The browser is the operator console. The experimental
policy and dashboard metrics are available for comparison via `--experimental`.

**Bench status (11/25):** three ESP32 pads are wired (camera left installed):
seat 0 = green/orange wires (GPIO 32), seat 1 = yellow/white (GPIO 33),
seat 2 = red/blue (GPIO 14). The board enumerated as `/dev/cu.wchusbserial110`
on this hub (it has also come back as `wchusbserial210`; check with `ls`). With the
11/25 detector fix, `tools/padcheck.py` passed **9/9 on all three seats** with no
crosstalk. Taps with gaps under ~200 ms merge by design, so the test cue asks for
one tap per second.
**Nano 33 IoT pads (11/28):** these are on `/dev/cu.usbmodem11201`.
- Wiring (12/1 table): seat 0 Ana = yellow/white on A6, seat 1 Ben =
  green/orange on A7, seat 2 Cy = red/blue on A0. Verified by pressing each pad. A1 is free. Re-plugging moves seats, so
  re-run the press test after any rewiring. Each pad runs from the 3V3 rail with a 1 kΩ resistor to
  the GND rail. Don't use A3 (I2S SCK) or A4/A5 (onboard I2C pull-ups).
- padcheck scores: 9/9, 8/9 and 6/9, with no crosstalk and no stuck ON. The
  misses were brief flickers while a hand rested and merged quick taps; the
  engine's 1.5 s regrab absorbs both.
- Nano finding: velostat stays compressed, so after a press a pad rests up to
  ~1700 higher (3300–3650 of 4095). The detector now releases on a fast drop
  from the press level, learns the new rest level for 1.5 s after a release
  (a re-touch must come back near the press level), and scales the ON
  threshold to the headroom left. Tests 13–15 cover this.
- Mic (11/29): INMP441 on the Nano works (SCK A3, WS A2, SD D4, L/R to GND).
  The first mic was miswired and smoked; the second is fine. The mic went
  silent whenever the pads were also running. The cause was per-sample double
  math with no FPU starving the I2S DMA. `hw_mic.h` now squares samples in
  integers, block by block. Measured: quiet room −49 dBFS average (−61 to −37),
  talking at arm's length −45 average and steadier around −40. The margin is
  small, so face the mic toward the seats. The Nano also prints only while the
  laptop holds the port open (`Serial.dtr()`).
- Servo (11/29): works on the Nano. Signal is on D9, powered from the bank's USB-A lead
  with ground shared to the Nano. A 45/225/135 sweep moved it, with no reset and no
  dropped heartbeat. Press the bank's button before testing: some banks turn off at
  low current.
  Direction (12/1): 135 is center. Facing the servo, lower angles turn right
  (90 = right) and higher angles turn left (180 = left). A wall charger fixed
  the bank's auto-off. Seat bearings in `app.py` are still placeholders.
- LED ring (12/1): works on the Nano. `HAS_LEDS 1`; DI goes to D6 directly (no
  74AHCT125), with 5V from the wall-charger rail and a shared GND. Red, green and
  blue fills and a one-pixel chase all rendered, with no errors or resets. Still
  to calibrate: which pixel faces which seat (`LED_OFFSET`), once it's mounted
  with the servo.
- Seat names (12/1): the defaults are Grok (seat 0, was Ana), Claude (seat 1,
  was Ben) and ChatGPT (seat 2, was Cy). Notes below still say Ana/Ben/Cy.
- Demo layout and calibration (12/1, `app.py`): `HANDOFF_BEARINGS = [135, 225,
  45]` puts Ana at 135 (the arrow's rest position, bottom of the dashboard),
  Ben at 225 (right on the dashboard) and Cy at 45 (left). The ring is calibrated
  with `LED_CENTER = 9.5` and `LED_DIR = -1`, so Ana lights LEDs 10-11, Ben 7-8 and
  Cy 1-2 (1-based). Seats sit between two LEDs, so both light. Recalibrate after
  re-mounting.
- Invitation fix (12/1): an offer stays up at least 3 s (`MIN_OPEN`) even if
  someone else takes the floor. Before this, Cy grabbing her pad 1 s after an
  invite to Ben cancelled it mid-turn and counted as Ben passing.
- Squeeze to join (12/1, `app.py`): a press under 1 s (`SQUEEZE_S`) by someone
  who isn't talking, while someone else holds the floor, is a request, not a
  turn. The speaker keeps the floor, and the requester's ring zone glows calm
  blue. At the first opening (speaker released and the regrab window passed),
  the earliest request is invited first, pointing by default or in Claude's
  style. Requests expire after 30 s. Asked-for invites don't train the style
  learner. Hardware run: Ana held, Cy squeezed, Ana let go, and Claude invited
  Cy with "Cy, welcome in! What's the best trip you've ever taken?"
- Autonomous flow (12/1, after a friends playtest):
  - The arrow follows whoever is talking, and every invitation turns it to the
    invitee. "point" vs "glow" now differ only in the light (bright, fast pulse
    vs. soft, slow glow).
  - A turn past about twice the group's usual (15-40 s, 25 s before history), or
    60%+ of the talk after 3+ turns, blinks that side of the ring red ("time to
    pass it on"). When they let go, someone else is invited after the usual pause.
  - An unanswered turn is picked up after the usual pause plus 2.5 s.
  - Start (big button) gets a topic from Claude, falling back to a local list,
    and resets the group.
  - Squeezers get no topic question; first-time speakers get the topic question;
    people who have spoken get a "what about you" angle.
  - The default page is minimal; "details" shows the operator view.
  - Ben's pad (green/orange, A7) twice fired on its own; reseat it before demos.
- Filming (12/1): the `hearth-demo` launch config (`--demo`) makes Start always
  give "What did you do over Thanksgiving break?" and starts the left-out
  heads-up at 25 s. A run of the video script (Claude and Grok trade movie
  turns, ChatGPT quiet): heads-up on Grok at 38 s; Grok let go; 1 s later the
  arrow went to ChatGPT with "ChatGPT, how did you spend your Thanksgiving
  break?". The main page shows a live mic meter (dB and quiet/talking).
- Open issue: after hours of uptime and many app restarts, the mic stopped
  reporting until the Nano reset. Light frames, fast servo swings and port
  reopens did not reproduce it. Before filming, unplug and replug the Nano and
  check that the meter moves ("no mic" means it stalled).
- Lights and escalation (12/1, third playtest round):
  - One light vocabulary: calm warm breathing; white on the speaker; blue =
    wants in; orange blink on the speaker = heads-up, wrap up soon; bright warm
    pulse with the arrow = your turn (point and glow look the same now); soft
    whole ring = a group prompt or new topic.
  - Lights warn first, then the arrow acts. The heads-up never moves the arrow.
    When the speaker lets go, the arrow turns to the next person immediately.
    If they keep going 6 s (`HEADS_UP_S`), it turns anyway.
  - Heads-up triggers: a squeeze waiting 5 s (both modes); the third person left
    out by the others for `exclude_limit()` (60 s early, about 36 s late; 1.5x
    as a backstop in conductor mode); the long-turn equation (rules mode); or
    Claude's `now: nudge`.
  - An invite made while the speaker still holds isn't counted as a pass until
    someone newly takes the floor.
  - Fourth playtest fixes (12/1): a waiting squeeze is always served first when
    the floor frees, even if Claude planned another invite (Claude had invited
    Grok while the person in Claude's seat waited). Claude's invites now obey
    the pass cooldown and the offer cap (it had re-invited ChatGPT 3 times in
    20 s). The heads-up runs 10 s before the arrow moves on its own.
  - Hardware run: ChatGPT squeezed, the heads-up blinked on Grok with the arrow
    still on Grok, Grok let go, and the arrow swung to ChatGPT at once.
- Claude conductor (12/1, `laptop/hearth/conductor.py`, on by default when a
  key is present; switch under details):
  - Claude makes the judgment calls. While someone holds, it gets a timeline
    every ~8 s and on each squeeze: turns, squeezes, 0-3 mic windows, invites
    and passes, shares and trends, topic, and the rule-of-thumb limit. Never
    audio or words.
  - It replies `now` (wait or nudge) and `when_free` (invite with style, line
    and after_s; group_prompt; new_topic; or wait). A planned invite is
    dropped if anyone retakes the floor during after_s, which protects flow.
    Silences are re-asked at +8 s, up to 4 times.
  - The local reflexes stay: the arrow follows the speaker, the squeeze glow,
    the blink display. If Claude errors with nothing recent, or is 5 s late
    for a gap, the rules decide.
  - `tools/eval_conductor.py` runs 10 hand-written scenarios against live
    Claude: 10/10 matched (flow, monologue plus squeezes, a story the table
    enjoys, two squeezes, awkward silence, thinking pause, repeated passer,
    laughter, forgotten pads, late dominance).
  - Hardware run: Grok, then Claude; ChatGPT squeezed mid-turn; when Claude let
    go, "ChatGPT, go ahead" and the arrow turned to ChatGPT. 4/4 calls OK.
- Second playtest round (12/1):
  - The nudge is an equation, `nudge_limit()` in `app.py`. It is lenient in
    minute 1, then patience halves by minute 3. Imbalance only bites as
    patience runs out, and the 60 s share trend (the derivative) tightens or
    relaxes it. Base 25 s: minute 1 at 90% gives 25 s; minute 5 balanced 18 s;
    minute 5 at 90% about 8 s. Floor 6 s.
  - During a nudge the arrow already points at who goes next, and their ring
    side warms.
  - After 20 s with no pad touched, Claude picks a new topic and the whole ring
    flashes.
  - Servo speed raised to 150 deg/s (was 60) now that it has its own supply.
    A fast 7-swing check showed no USB drop.
- Topic (12/1): the dashboard topic box (`/api/topic`) is sent to Claude, which
  turns invitation lines into an easy question about it.
- Claude key: the `hearth-nano` launch config reads `~/.hearth_anthropic_key`
  (outside the repo). Without it the advisor stays local-only.

**Servo (11/26):** signal on GPIO 13, `HAS_SERVO 1`, clamped to 20–250°, 60°/s.
It **must have its own 5 V supply** (a cut USB-A lead into a power bank or
charger) with ground shared to the ESP32 GND. On the board's 5V pin the ESP32
rebooted, and on a second USB port through the same hub the serial port dropped.
With separate power, a sweep through 20/250/90/180/135 ran with no reset and no
false pad events. A cut USB-C lead gives 0 V, because USB-C needs a device on
the other end before it supplies power. LEDs, vibes and the mic are still disabled. The configured LED pin (22) and mic pins (25/26/27) are camera pins: **unplug the camera module** before wiring them. The Nano pin map has compile evidence only. Record the board, seat,
test and result here when that status changes.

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
   the pad stuck ON. Regression tests 8–9 cover this. Three-pad finding (11/25):
   after a release dip the pads climb back slowly (+400–500 over seconds), and
   one settled +350 higher after a press. That read as a hand and stuck ON.
   ON now needs a **fast rise** (+300 within 0.5 s). Idle slow climbs are
   learned (tau 2 s). A fast drop below the ON line releases. Tests 10–12.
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
