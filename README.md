# HEARTH

A three-seat tabletop icebreaker for ECE/CS M119. Hold your pad while you talk.
When two seats exchange turns, the centerpiece can point toward the third seat
and pulse its light. Anyone can take the opening or let it pass.

## Rehearse on a laptop

From the project root, run the following, then open http://localhost:8000.

```sh
cd laptop
python3 -m hearth --no-board
```

1. Hold key **1** for two seconds and release. Within five seconds, do the same with **2**.
2. After the release settles, the operator view should point to seat **3**. Press **3** to take the opening, or wait five seconds for it to fade.
3. Release all pads and click **New group**. Repeat with **2** then **3**. This time seat **1** gets the invitation.

The default demo runs offline. Touch identifies the seat. If a connected mic
detects elevated sound, the app can wait up to three seconds from release before
offering the opening. No audio recording or transcription is required.

## Bench and demo

Run `python3 -m hearth` from `laptop/` for USB serial, or pass `--port DEVICE`.
One ESP32 pad has been exercised on hardware. The full three-seat build,
servo bearings, mic timing in crowd noise, and required Nano 33 IoT need bench
validation. Follow [the wiring guide](docs/WIRING.md) and run
`python3 tools/padcheck.py` from the root for each pad. Button 0 starts a new
group in demo mode.

The original four-seat multi-goal prototype runs with `--experimental`.
The scripted scenarios in `tools/simulate.py` target that mode.
See [the team handoff](CLAUDE.md) for design decisions and demo priorities.

## Tests

```sh
bash firmware/tests/run.sh
(cd laptop && python3 -m unittest discover -s tests)
```
