# HEARTH

A table centerpiece that notices who goes unheard and gently tunes a
conversation among strangers. ECE/CS M119. See `CLAUDE.md` for the design,
and `docs/WIRING.md` for what to build next.

## Run it
```bash
cd laptop
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt   # once
.venv/bin/python -m hearth                  # with the board plugged in
.venv/bin/python -m hearth --no-board       # pure simulation
```
Open http://localhost:8000. Hold a seat (or keys 1–4) to simulate a pad.
Optional: `export ANTHROPIC_API_KEY=...` for Claude-written prompts (falls
back to a built-in bank automatically).

## Firmware
```bash
./run.sh                      # build + flash ESP32 + serial monitor
python3 tools/padcheck.py     # spoken pad acceptance test
python3 tools/capture.py -s 5 --send "S 90"   # send a command, read output
```

## Tests
```bash
firmware/tests/run.sh                              # pad detector (host C++)
cd laptop && python3 -m unittest discover -s tests # engine + policy
python3 tools/simulate.py ignored                  # end-to-end, app running
```
