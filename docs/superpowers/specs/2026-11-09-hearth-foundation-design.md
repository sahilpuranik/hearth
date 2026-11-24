# HEARTH technical foundation: design

Date: 2026-11-09. Status: **draft, awaiting team approval**. Nothing is built yet.

Labels used below:

- **[team]** — the team said this, or the course fixes it.
- **[call]** — a decision made by the designer that the team has not explicitly chosen. Reject any of these.
- **[verify]** — a hardware fact or assumption to confirm at the bench before relying on it.

---

## 1. Intent

HEARTH is a table centerpiece for small groups of strangers. It notices who is not being heard and
nudges the group toward a goal it chose. **[team]**

This document designs the *foundation*: the structure, interfaces, tools and tests that later work
builds on. No real sensor behaviour is known yet, and parts or the interaction itself may change
after the first bench session. So the foundation's job is to make those changes cheap: a change in
how we sense should touch one module, a change in a threshold should touch one config line, and a
change in the design should leave a written trail.

### What the grading tells us [team: course page]

- Midterm 2026-11-16 grades the **plan**: are the inputs and outputs appropriate (8 of 15 points),
  is it useful (5). A working system is not required. A simulator run is supporting evidence.
- Final demo 2026-12-02: "Intelligent" is the largest row (3 points). "Beyond screen", "useful",
  and the two appropriateness rows are 2 each. "Robust" and "novel" are 1 each.
- Demo setting: groups of 2–4 walk up for a few minutes in a loud, crowded room, continuously.

Two consequences shape the design:

1. **HEARTH must do something visibly intelligent within about 60 seconds** of a group sitting
   down, and reset itself when they leave. Reasoning that needs ten minutes of data will never be
   seen.
2. **The laptop must stay in the background.** If graders look at a screen, "beyond screen" and
   "output appropriate" suffer.

## 2. Goals, non-goals, anti-goals

**Goals**

- G1. All reasoning runs and is tested with no hardware attached.
- G2. Replacing how the floor is sensed (pads → something else) changes one module.
- G3. Every tunable number lives in one config file with a note saying whether it is a guess or a
  measurement.
- G4. A real session can be recorded and replayed exactly, and becomes a regression test.
- G5. No network or LLM failure can stall or blank the object.
- G6. A coding agent with no context can find the right place to make a change from `AGENTS.md`.
- G7. First bench session produces recorded measurements, not rewritten code.

**Non-goals** (for this project, not just this phase)

- Speech recognition, transcripts, or recognising people by voice.
- WiFi or TLS on the Nano (kept possible, not built).
- Custom PCB, mobile app, cloud backend, more than one table.
- Remembering individuals across sessions.

**Anti-goals** (would make it a failure even if it works)

- Feeling like surveillance. No audio leaves the Nano and none is stored (see 6.2).
- Publicly singling out the person who talks too much. The pointer *invites* the unheard; the cue
  to the dominant speaker is the private vibration.
- Nagging. Interventions are rate-limited.
- A demo that only makes sense if you read the laptop.
- Behaviour nobody can explain. Every decision records its reason.

## 3. System shape

```
 Nano 33 IoT (firmware)                      Laptop (Python, "hearthd")
 ┌──────────────────────┐   wire protocol   ┌───────────────────────────────────────────┐
 │ pads ─┐              │  USB serial [call] │ transport ─► perception ─► conversation   │
 │ mic  ─┼─► frames ────┼──────────────────► │  (serial |     (floor,        model       │
 │ IMU  ─┘              │                    │   sim |        turns)     (turn log,     │
 │                      │                    │   replay)                  metrics)       │
 │ pointer ◄┐           │                    │                               │           │
 │ ring    ◄┼─ commands ◄────────────────────┤ embodiment ◄── policy ◄───────┘           │
 │ buzz    ◄┘           │                    │ (seat→angle,    (goal, choose,            │
 │ fallback behaviour   │                    │  patterns)       adapt)──► wording (LLM)  │
 └──────────────────────┘                    │                              │            │
                                             │ session log (JSONL) ◄── everything         │
                                             │ prompt surface + debug view (local web)   │
                                             └───────────────────────────────────────────┘
```

**The Nano is a thin I/O device; the laptop is the brain. [call]** The Nano samples sensors, runs
actuator patterns, and has a simple standalone behaviour. The laptop does everything that needs
tuning, memory, or the network.

Why: thresholds and logic will change daily once hardware exists, and changing Python and
replaying a log is far faster than reflashing. It also removes the Nano's WiFi/TLS instability from
the critical path.

**Open risk [team to resolve]:** the course page says the agent is "driven by the Arduino Nano 33
IoT" and does not say whether a tethered laptop may do the reasoning. The accepted proposal already
includes a laptop. Ask the TA. The design hedges either way: transport is swappable (3.1), and the
Nano does all sensing and actuation plus a standalone mode.

### 3.1 Seven invariants

These are what later contributors must not break. They go at the top of `AGENTS.md`.

1. **The core is pure and time comes from events.** Perception, conversation model and policy are
   functions of (state, event) → (state, outputs). They never read the wall clock, the network, or
   a file. This is what makes replay exact.
2. **Nothing downstream of perception knows what a pad or a mic is.** It sees seats, turns and
   feedback (section 5.2).
3. **Policy never waits on the network.** Wording is requested with a deadline and always has a
   local fallback.
4. **The protocol schema is the only source of the wire format.** Generated files are never edited.
5. **Every tunable lives in config with provenance** (`guess` or `measured <date>`).
6. **Every decision carries a reason and is logged.**
7. **Device commands set state; they are not queued.** Sending one twice or losing one is harmless,
   and the device is safe with no host.

## 4. Wire protocol

**Format [call]:** newline-terminated ASCII lines over USB CDC serial. One message per line, a
short type tag, comma-separated integer fields.

Why text: any teammate can read it in a serial monitor, it logs as-is, and a weak agent can debug
it. Volume is small (about 50 lines/s of roughly 40 bytes).

**Single source [call]:** `protocol/hearth_protocol.toml` lists every message, its fields, units
and ranges. A generator script writes `firmware/hearth/src/core/protocol_gen.h` and
`hearth/protocol/_gen.py`. `make check` fails if generated files are stale.

**Messages, first version.** Field details are the builder's to settle; the set and semantics are
the design.

Device → host:

| Message | When | Carries |
|---|---|---|
| `HELLO` | on connect, on request | protocol version, firmware build id, number of seats, capability flags, last reset cause |
| `SENSE` | 50 Hz **[call]** | sequence number, device ms, raw reading per pad, mic level features (6.2), IMU tap flag, bitmask of readings blanked this frame (6.4) |
| `EVENT` | as it happens | button press, fault, entered/left standalone mode |
| `ACK` / `ERR` | reply to a command | command sequence number, error code |
| `LOG` | debug | free text |

Host → device:

| Message | Meaning |
|---|---|
| `HELLO` | request identity |
| `BEAT` | host is alive, 1 Hz. No beat for 3 s **[call]** → device enters standalone mode |
| `CONFIG` | thresholds the standalone behaviour uses, brightness cap |
| `POINT` | target angle in degrees, speed |
| `RING` | pattern id plus parameters (colours, seat sector, rate). Animation runs on the device |
| `BUZZ` | seat, pattern id, duration |

Rules:

- Version mismatch in `HELLO` → host refuses to run and says which side to update.
- Sequence gaps in `SENSE` are counted and logged, never fatal.
- The device sends *raw* pad readings. Deciding "hand present" happens on the laptop so thresholds
  can be retuned against recorded data. The device has its own crude estimate used only in
  standalone mode.

**Transport interface:** `open / read_line / write_line / close`. Three implementations:
`SerialTransport`, `SimTransport` (section 8), `ReplayTransport` (section 9). A WiFi or BLE
transport would be a fourth and would add its own framing/checksum. **[call]**

## 5. Laptop software

Python 3.12, `uv` for the environment, `pytest`, `ruff`, `pyright`, `pyserial`. **[call]**
Runtime is a single `asyncio` loop: one task reads the transport, the pure core runs on each
frame, LLM calls are background tasks.

### 5.1 Layout [call]

```
hearth/
  protocol/      generated types + line encode/decode
  transport/     serial, sim, replay
  perception/    raw frames → semantic events (the only place that knows about pads and mics)
  conversation/  session state, turn log, metrics
  policy/        goals, intervention choice, adaptation
  wording/       LLM providers, deadline, canned bank, pre-generated pool
  embodiment/    interventions → device commands (seat angles, patterns)
  surface/       local web page: prompt display + debug view
  log/           session log write/read
  app.py         wires it together
sim/             simulated device + scenario scripts
firmware/        Nano code (section 7)
bringup/         standalone bench sketches (section 10)
config/          hearth.toml, calibration.toml
protocol/        hearth_protocol.toml + generator
docs/            decisions/, hardware/, superpowers/specs/
tests/
```

### 5.2 Perception: the seam that absorbs hardware change

Perception turns `SENSE` frames into these events and nothing else crosses the boundary:

| Event | Meaning |
|---|---|
| `SeatJoined(seat)` / `SeatLeft(seat)` | someone is / is no longer at that seat |
| `TurnStarted(seat, confidence)` / `TurnEnded(seat)` | that seat has / gave up the floor |
| `Overlap(seats)` | more than one claims the floor |
| `Silence(duration)` | nobody has the floor |
| `Energy(level)` | coarse group energy, 0–1 |
| `Feedback(seat or None, kind)` | someone signalled "that helped" / "not now" |
| `GoalSelected(goal)` | the group picked connect / energize / decide |

First implementation ("pads + mic"):

- **Hand present** per pad: adaptive baseline plus relative threshold with hysteresis. Never an
  absolute threshold, because Velostat drifts. Re-baselines when a seat is empty.
- **Speech gate** from mic features: is there speech-like sound near the table at all.
- **Floor** = hand present AND speech gate, with a confidence. If the mic proves useless, the gate
  can be weakened by config, but see the modality risk in section 12.
- Short gaps are bridged (a lifted hand for under about 1 s **[call, guess]** does not end a turn).

If pads are replaced (capacitive foil, buttons, a passed token, two mics), that is a new perception
implementation emitting the same events. Nothing else changes.

How `GoalSelected` and `Feedback` are physically produced is **undecided [team]** (section 12).
Until then they come from the debug view and keyboard.

### 5.3 Conversation model

State for one session: seats present, the turn log, and metrics. Metrics are a list of small named
pure functions over the turn log, so adding one is adding one function and one test.

Initial metrics **[call]**:

- floor share and turn count per seat; time since each seat last had the floor;
- **followed-by**: after seat X's turn, who took the floor next and how soon (the response graph);
- **unanswered**: X's turn was followed by silence longer than a threshold, or by the previous
  speaker simply carrying on. Counted per seat;
- overall pace (turns per minute) and energy.

Honesty note: this measures *who takes the floor after whom*, a proxy for "responded to". It
cannot tell a reply from a change of subject. Present it as a proxy.

**Timescales [call].** Two layers, same metrics, different windows:

- *Fast (visible within about a minute):* someone has joined but not had the floor; one seat holds
  the floor far longer than the others; a turn got no uptake.
- *Slow (minutes):* a seat that keeps going unanswered even though it talks.

**Groups of two:** the response graph is meaningless with two seats. The model falls back to
balance, turn length and silence. State this in the presentation rather than hide it.

**Session lifecycle [call]:** `Idle` (attract mode) → `Joining` (each hand that lands lights its
ring sector immediately, which teaches the interaction in seconds) → `Active` → all seats empty for
about 8 s **[guess]** → `Idle`. Session state resets; what the policy has learned persists.

### 5.4 Policy

Input: conversation state + active goal. Output: zero or one intervention, with a reason.

Interventions:

| Intervention | Output | Used for |
|---|---|---|
| `Invite(seat)` | pointer turns to seat, their ring sector glows | bringing in the unheard |
| `PrivateNudge(seat)` | vibration in the current speaker's pad | "leave room for others", felt only by them |
| `Prompt(seat, intent)` | worded line on the prompt surface, pointer indicates addressee | a question that bridges two people or restarts a stalled table |
| `Ambient(state)` | ring pattern | show goal and group state continuously |

Goals change both what is scored as success and which interventions are preferred **[call]**:

- **connect**: success = everyone has been followed by someone. Prefers `Invite`, bridging prompts.
- **energize**: success = pace and energy up, turns short. Prefers quick-fire prompts, livelier ring.
- **decide**: success = every seat has weighed in, then convergence. Prefers round-robin `Invite`.

Rules: a minimum gap between interventions, never interrupt mid-turn with a public cue, never
target the same seat twice in a row. All in config.

**Adaptation [call]:** after each intervention, score the outcome over a short window (did the
invited seat take the floor, did balance improve) plus any explicit `Feedback`. A simple bandit per
goal shifts preference among intervention types. Weights persist in a small JSON file, so HEARTH
visibly changes over a demo day. The debug view shows what it has learned and why it last acted,
which is the evidence for "intelligent".

### 5.5 Wording (the LLM)

The LLM only turns a `Prompt` intent into a sentence. It never decides whether or when to act.

- Interface: `word(intent, context) -> str` with a deadline (about 2.5 s **[guess]**).
- Providers behind one interface: Claude first (`claude-haiku-5-5`, chosen for latency), Groq
  second, canned bank last. **[team: Claude or Groq; ordering is call]**
- **Pre-generated pool:** during quiet moments, wording for likely next intents is generated in the
  background, so delivery is usually instant.
- Context given to the model: goal, seat colours, who has been quiet, which prompts were already
  used and how they landed. No audio and no transcript exist.
- Keys come from `.env`, which is git-ignored; `.env.example` is committed.

**Weakness to know about:** without knowing what people said, the LLM's lines are tailored to the
group's *shape*, not its *content*. The intelligence graders see is mostly the structural reasoning
and adaptation. Do not oversell the LLM in the presentation.

### 5.6 Seats are colours [call]

Each seat has a colour, shown on its pad and on its 3-LED sector of the 12-LED ring. Prompts say
"Blue, ask Green…". No names are collected.

### 5.7 Prompt surface and debug view

One small local web server (FastAPI with server-sent events, plain HTML, no front-end framework)
**[call]** with two pages:

- `/` — the prompt surface: one large line of text, seat colour as background. Nothing else.
- `/debug` — live seats, turn log, metrics, last decision and its reason, link health, learned
  weights. For the team and for explaining the reasoning to graders, not part of the experience.

Whether prompts should instead be spoken is **undecided [team]** (section 12). The surface is an
interface, so speech would be another implementation.

### 5.8 Session log

Append-only JSONL, one file per run. It records every raw line in, every semantic event, every
decision with reason, every command out, every wording request and result. Config and git commit
are written in the header.

## 6. Hardware plan

Pin numbers and electrical details here are a starting plan. `firmware/hearth/pins.h` will be the
single source for pins; `docs/hardware/wiring.md` documents it.

### 6.1 Facts the design relies on

- The Nano 33 IoT is 3.3 V logic and its pins are **not 5 V tolerant**. A pin sources only a few mA.
- The 5 V pin gives 5 V out only if the VUSB solder jumper on the underside is bridged. **[verify]**
- I2S on this board uses fixed pins (A2, A3 and D4 per the board variant). **[verify]**
- It has an onboard IMU (LSM6DS3), free to use. It sits on the I2C bus, which is A4/A5 with
  onboard pull-ups, so **A4 and A5 cannot be pad inputs**.
- That leaves exactly four analog pins for pads: **A0, A1, A6, A7**. There is no spare analog pin;
  a button or anything else must be digital.
- The SG90 turns about 180°, not a full circle (see 6.7).

### 6.2 Microphone

One INMP441 on I2S, in the centerpiece. The Nano computes per 20 ms window: overall level and a
rough speech-band share. **Only these numbers leave the Nano; audio is never transmitted or
stored. [call]** This is a privacy property worth stating to graders. (A bench sketch can dump raw
audio for characterisation; it is not part of the product firmware.)

### 6.3 Pads

Copper tape / Velostat / copper tape sandwich, in a voltage divider to an analog pin. Up to four
seats. **[call]**

Known concern: a resting hand applies little force, and Velostat is noisy with drift and
hysteresis. **Candidate B, to test at the same bench session:** the copper foil alone as a
capacitive touch pad (the SAMD21 supports this via the FreeTouch library on certain pins
**[verify]**), which detects a hand with zero force. Section 5.2 makes either choice a local change.
Likely limit: only A0, A1 and A7 appear usable for capacitive sensing while the IMU is in use, so
Candidate B may support three seats, not four. **[verify]**

### 6.4 Interference to design around [verify all]

- The vibration motor sits in the pad it shares with the pressure sensor. Pad readings are ignored
  during a buzz and briefly after.
- Servo motion is acoustically and electrically noisy next to the mic. Mic features are flagged
  invalid while the servo moves.
- Writing the LED ring briefly blocks interrupts. Check for servo twitch and I2S glitches.
- The servo is detached when idle to stop buzzing and save power.
- Ring brightness is capped in firmware (full white on 12 LEDs is about 0.7 A).

All such interlocks live in one firmware module so they are found in one place.

### 6.5 Power [call, verify]

- Nano: powered and connected by USB from the laptop.
- Actuators (servo, ring, motors): a separate 5 V rail from the power bank, grounds joined, the two
  5 V rails **not** joined. A 470–1000 µF capacitor across the rail at the servo.
- Some power banks switch off at low draw. Check ours.
- Motors are rated 3 V: drive from the 5 V rail through an NPN transistor with flyback diode and a
  capped PWM duty, or from 3.3 V if that proves cleaner.
- Ring data: through a 74AHCT125 if we have one. Without it, try direct with a 330–470 Ω series
  resistor and a short wire.

### 6.6 Parts

In hand **[team]**: INMP441 I2S microphone modules (3), SG90 micro servos (3, about 180°),
WS2812B 12-LED ring (5 V), 10 mm 3 V coin vibration motors (multi-pack), 1/4" copper foil tape
with conductive adhesive, Velostat sheet, Arduino Nano 33 IoT(s), a USB power bank (model
unknown), Mac laptops.

Needed and **not confirmed [team]**: 4 NPN transistors, 4 diodes, 4 × 1 kΩ, assorted 1 kΩ–47 kΩ
(pad dividers), 1 × 330–470 Ω, 1 × 470–1000 µF, 1 × 74AHCT125 (optional), a pushbutton
(optional), breadboard, wire. Roughly $10 if not available from a lab. Budget is $50 total and
mostly spent.

Bench sketches that need an unconfirmed part say so at the top and are independent of each other,
so whatever is in hand can be tested.

### 6.7 Seat geometry [call]

The servo covers about 180°, so the pointer cannot reach seats all the way round. **Seats sit on a
half-circle in front of the centerpiece**, at fixed angles within the servo's range (for four
seats, roughly 25°, 70°, 110°, 155° **[guess]**). This suits the demo, where a group walks up to
one side of a table. `POINT` takes 0–180°. The seat-to-angle map is config.

If the team wants seats all the way round, the cheapest change is a double-ended pointer whose
active end is shown by the ring sector. That would be a new decision record and an embodiment
change only.

## 7. Firmware

- Toolchain: `arduino-cli` with a `sketch.yaml` build profile pinning the board core and every
  library version. Opens in the Arduino IDE too. **[call]**
- Structure: a non-blocking loop, no `delay()`. Modules: `pads`, `mic`, `imu`, `pointer`, `ring`,
  `haptics`, `link`, `interlocks`, `standalone`.
- `src/core/` holds logic with no Arduino includes (protocol encode/decode, pattern state machines,
  the standalone rule). It is compiled and unit-tested on the laptop with the system C++ compiler.
- **Standalone mode:** when the host is silent for 3 s, the ring shows a distinct "on my own"
  pattern and the pointer slowly favours the seat that has had its hand down least. Fixed rule, no
  learning. When the host returns, it resumes.
- Reports its reset cause in `HELLO` so brownouts are visible in logs.

## 8. Simulator

`SimTransport` is a fake device that speaks the real protocol: it emits `SENSE` lines and accepts
commands, tracking where the pointer points, what the ring shows and which pad is buzzing.

It is driven by **scenario scripts**: who sits when, who talks for how long, who never gets
followed. Noise is a parameter (pad dropouts, mic floor, lifted hands) so we can ask "does this
still work if hands leave pads 30% of the time?" before knowing the real answer.

A viewer (in `/debug`) draws the table, pointer, ring and buzzes. This is the midterm demo.

## 9. Testing

- **Unit:** each metric, perception rule and policy rule, with hand-built event lists.
- **Scenario:** run a scenario through the full pipeline against the simulator and assert on
  decisions ("by 60 s it has invited seat C at least once", "never two interventions within the
  minimum gap").
- **Replay / golden:** `ReplayTransport` feeds a recorded session log back in. Decisions must match
  the recorded ones unless the change is intended, in which case the golden file is updated in the
  same commit with a reason.
- **Failure:** wording provider times out, errors, returns junk; transport drops, stalls, sends
  garbage lines; version mismatch.
- **Firmware:** `src/core` unit tests on the laptop; the full sketch must compile.
- **One command:** `make check` runs lint, types, all tests, the stale-generated-files check and
  the firmware compile. GitHub Actions runs the same command.

## 10. Bench kit (built first)

A bench session may be on 2026-11-10 or 11-13, so this comes before everything else.

`bringup/` holds standalone sketches that depend on nothing else in the repo. Each prints
plot-friendly lines and states at the top what to look at and what to write down:

1. pad as pressure sensor (raw values: empty, resting hand, pressing; drift over 5 minutes)
2. pad as capacitive foil (Candidate B)
3. mic level in a quiet room, with speech at table distance, and with loud background
4. servo sweep, watching the supply for dips
5. LED ring at capped brightness
6. vibration motor on its transistor; can it be felt through the pad; effect on the pad reading
7. everything at once for 10 minutes: resets, twitching, glitches
8. serial throughput at the planned frame rate

`docs/hardware/findings.md` is a dated template the team fills in. Numbers from it go into
`config/calibration.toml` marked `measured`.

## 11. Leaving a trail

- `AGENTS.md` at the root (with `CLAUDE.md` importing it): the seven invariants, the repo map, the
  commands, and recipes: *add a metric, add an intervention, add a ring pattern, change a pin,
  swap the floor sensor, add a protocol message, add an LLM provider*.
- `docs/decisions/NNNN-title.md`: one short record per design decision or reversal: what, why, what
  it replaced. The **[call]** items in this document become the first records. A change that
  contradicts a record must add a new one.
- `config/*.toml`: every value has a unit and a provenance comment.
- Golden-file updates and protocol version bumps require a reason in the commit.

## 12. Open questions and risks

For the team:

1. **Tethered laptop** — confirm with the TA (section 3).
2. **Goal selection and feedback inputs** — what physical action picks the goal and says "that
   helped"? Candidates: a pushbutton on the centerpiece, a tap on the table (IMU), a double
   squeeze of a pad. Decide after the bench session.
3. **Prompt delivery** — text on a screen, or speech? In a loud room speech may be inaudible; a
   screen costs "beyond screen" points.
4. **Is "decide" a real goal for strangers at an icebreaker?** It may be the weakest of the three.
5. **Spare parts** — section 6.6.

Risks:

- **If the mic is useless in the loud room, only one input modality remains** and a fixed course
  requirement fails. Test early. Backup modality: IMU table taps (already a candidate input above).
- People may not keep a hand on a pad. The simulator's noise parameter and Candidate B address
  this; so might reframing the pad as a "talking stone" ritual.
- Short sessions limit what slow-timescale reasoning can show (section 5.3).

## 13. Build order

| Phase | What | Target |
|---|---|---|
| 0 | Bench kit and findings template | before first bench session |
| 1 | Repo skeleton: protocol schema and generator, core types, transport interface, simulator, session log, replay, `make check`, `AGENTS.md`, first decision records | |
| 2 | Perception, conversation model, policy with adaptation, canned prompts, scenario tests, debug view | midterm 2026-11-16 (simulator demo) |
| 3 | Firmware proper, serial transport, calibration from findings | |
| 4 | LLM wording with pre-generated pool, prompt surface | |
| 5 | Standalone mode, long-run tests, real recorded sessions as golden tests, demo-day runbook | demo 2026-12-02 |

**Cut line for the midterm [call].** The minimum for 2026-11-16 is: a scenario runs through
perception, the conversation model and a rule-based policy, and the viewer shows the pointer, ring
and buzz responding with a reason for each decision. If time is short, cut in this order:
adaptation, the energize and decide goals, viewer polish. The bench kit is never cut.

**Course requirements this must satisfy [team: course page].** Two or more different input
modalities sensed concurrently and combined in a way the application motivates; two or more
different output modalities; a modality is a distinct channel (audio, vision, motion, touch,
proximity, force) and two signals on one channel count as one; one named application domain;
intelligence rather than a fixed script; works in a live demo; extra hardware at most $50.
HEARTH's inputs are force/touch (pads) and audio (mic); its outputs are motion (pointer), light
(ring), vibration (pad) and text (prompt).

## 14. Left to the builder

Exact field layouts in the protocol; threshold values (all start as guesses); scenario script
syntax; bandit algorithm details; ring and buzz pattern designs; the look of the debug view; choice
of C++ test header; Groq model name (configurable).
