# HEARTH wiring and build steps

Do these **in order**. Each step ends with a **minimum test**. Don't start the
next step until that test passes. Every part is off in firmware until you turn
on its flag in `firmware/hearth_node/board_config.h` (`NUM_PADS`, `HAS_SERVO`,
`HAS_LEDS`, `NUM_VIBES`, `NUM_BUTTONS`, `HAS_MIC`), then flash with
`./run.sh` (or `arduino-cli compile/upload`, see README).

## Power and ground (read first)

| Rail | Source | Feeds |
|---|---|---|
| 3.3V | board 3V3 pin | pads, mic, 74AHCT125 is **not** on this rail |
| 5V | USB power bank (separate cable) | servo, LED ring, vibration motors, 74AHCT125 VCC |
| GND | **one shared ground**: board GND tied to power-bank GND | everything |

- Without a shared ground, the servo and LEDs act randomly.
- Put a 470–1000 µF electrolytic across the 5V rail near the servo/ring (stripe = −).
- Never feed 5V into a board GPIO. The Nano 33 IoT is not 5V-tolerant.

## Pin map

| Part | ESP32-WROVER (now, **camera unplugged**) | Nano 33 IoT (final) |
|---|---|---|
| Pad seat 1..4 | GPIO 32, 33, 34, 35 | A0, A1, A6, A7 |
| Vibe seat 1..4 (NPN base via 1k) | GPIO 18, 19, 21, 4 | D2, D3, D5, D10 |
| Servo signal | GPIO 23 | D9 |
| LED ring data (via 74AHCT125) | GPIO 22 | D6 |
| Button: goal | GPIO 13 → GND | D7 → GND |
| Button: "not helpful" | GPIO 14 → GND | D8 → GND |
| Mic SCK / WS / SD | GPIO 26 / 25 / 27 | A3 / A2 / D4 (fixed by the core) |

Seat N in the dashboard = pad index N-1 in firmware.

---

## Step 0: unplug the ESP32 camera module (1 min)
The camera uses most GPIOs we need. We don't use it.
**Test:** `python3 tools/padcheck.py` still says ALL PASS for seat 1.

## Step 1: build pads 2–4 (suggest: Naren)
Copy pad 1 exactly: copper-tape electrode / velostat / copper-tape electrode
on cardboard, about a palm in size.
- One electrode → 3.3V. Other electrode → pad pin, **and a 1 kΩ from that pin to GND**.
- **Tape the sandwich firmly closed on all edges** so it stays slightly
  compressed. On 11/24, a wiggling hand broke contact on pad 1 (reading fell to ~14).
  A pre-compressed sandwich should rest around 1500–2000.
- Then set `NUM_PADS` to the number of wired pads. An unwired pin floats and makes fake events.

**Test (per pad):** `python3 tools/padcheck.py --seat <0-based index>`.
The Mac speaks the steps and grades them. Need: ALL PASS.

## Step 2: servo pointer (suggest: Samanyu)
SG92R (270°): brown → GND, red → **5V bank**, orange → servo pin. Glue a
lightweight pointer (straw, or a 3D-printed/cardboard flame) to the horn.
Set `HAS_SERVO 1`.
**Test:** `python3 tools/capture.py -s 6 --send "S 0" ` then `"S 270"`, then `"S 135"`.
It sweeps smoothly, then goes quiet (it stops pulsing after it settles).
Then point it at each seat and write those angles into `DEFAULT_BEARINGS`
in `laptop/hearth/app.py` (0..270).

## Step 3: LED ring (suggest: Samanyu)
12× WS2812 ring: 5V → bank 5V, GND → shared GND, DIN ← **74AHCT125**:
pin 14 VCC → 5V, pin 7 GND → GND, pin 1 (1OE) → GND, pin 2 (1A) ← LED pin,
pin 3 (1Y) → 220 Ω → ring DIN. Tie unused inputs (pins 5, 9, 12) to GND.
Set `HAS_LEDS 1`.
**Test:** start the app (`laptop/.venv/bin/python -m hearth` in `laptop/`). The
physical ring should match the ring preview on the dashboard (goal color,
white pixel toward whoever holds the floor). Quit the app, and within 3 s the
ring falls back to slow amber breathing.

## Step 4: buttons (5 min)
Pushbutton between the pin and GND (internal pull-up, no resistor needed).
Set `NUM_BUTTONS 2`.
**Test:** `python3 tools/capture.py -s 8`, press each: you see `B 0` / `B 1`.
In the app, button 0 cycles the goal (ring flashes the new color).

## Step 5: vibration motors in the pads (suggest: Naren)
Per seat: motor red → 5V, motor black → NPN **collector**; NPN **emitter** → GND;
NPN **base** ← 1 kΩ ← vibe pin. Diode across the motor, **stripe toward 5V**
(flyback). Glue the motor under the pad's bottom cardboard, **not inside the
velostat sandwich**. Set `NUM_VIBES`.
(NPN pinout: check your part number. 2N2222/PN2222 is E-B-C with the flat side facing you.)
**Test A:** `python3 tools/capture.py -s 5 --send "V 0 3"`: three buzzes in pad 1.
**Test B (important):** rest a hand on the pad, send `V 0 6`. The capture must
show **no** `P 0 0` (the buzz must not read as a lift).

## Step 6: microphone (INMP441)
VDD → 3.3V, GND → GND, L/R → GND, SCK/WS/SD per the pin map. Set `HAS_MIC 1`.
Use one mic. The other two are spares. Direction finding isn't worth it in 8 days in a loud room.
**Test:** `python3 tools/capture.py -s 10`. `M` lines appear every 100 ms.
Talking near it should read 15+ dB above silence. In the app the "mic dB" stat moves.

## Step 7: Nano 33 IoT swap (when it arrives)
Move each wire to the Nano column of the pin map. Then:
`BOARD=nano PORT=/dev/cu.usbmodemXXXX ./run.sh` and redo the tests for steps 1–6.
Pin choices for the Nano are compile-checked but **not yet tested on hardware**. Watch for
Servo/I2S/PWM timer conflicts.
