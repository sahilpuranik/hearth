#!/usr/bin/env python3
"""Guided, spoken acceptance test for one seat pad (~45 s).

  python3 tools/padcheck.py            # seat 0
  python3 tools/padcheck.py --seat 2   # after wiring pad 2 (set NUM_PADS >= 3)
  python3 tools/padcheck.py --seat 1 --label "green wire"   # spoken pad name
  python3 tools/padcheck.py --identify "green" "red" "yellow"  # which seat is which

Events on other seats during a check are reported as crosstalk (a FAIL).

The Mac speaks each instruction (macOS `say`), records the board's P events,
and grades each step. Run this for EVERY new pad before trusting it.
Also saves a raw CSV to data/ so failures can be replayed in
firmware/tests/run.sh <csv>.
"""
import argparse
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "laptop"))
from hearth.serial_port import DEFAULT_PORT, open_port  # noqa: E402

# (spoken cue, seconds, expectation)
#   ("none")         no events at all
#   ("on")           exactly one ON, no OFF
#   ("off")          exactly one OFF, no ON
#   ("taps", n)      n ON events (and n OFFs, last one may land in next step)
#   ("onoff")        exactly one ON then one OFF (no flicker)
STEPS = [
    ("Hands off the pad.", 5, ("none",)),
    ("Rest your hand lightly on the pad, and keep it there.", 5, ("on",)),
    ("Lift.", 3, ("off",)),
    ("Three taps, about one per second. Now.", 6, ("taps", 3)),
    ("Press firmly and hold.", 3, ("on",)),
    ("Lift.", 3, ("off",)),
    ("Rest your hand and wiggle it around, but keep it on the pad.", 6, ("on",)),
    ("Lift, and hands off.", 4, ("off",)),
    ("Stay off. Almost done.", 4, ("none",)),
]


def say(text):
    try:
        return subprocess.Popen(["say", "-r", "200", text])
    except FileNotFoundError:
        print(f"  >>> {text}")
        return None


def grade(exp, evs):
    ons = sum(1 for e in evs if e == 1)
    offs = sum(1 for e in evs if e == 0)
    k = exp[0]
    if k == "none":
        return ons == 0 and offs == 0
    if k == "on":
        return ons == 1 and offs == 0
    if k == "off":
        return offs == 1 and ons == 0
    if k == "taps":
        return ons == exp[1] and offs in (exp[1], exp[1] - 1)
    return False


def wait_hello(port):
    # opening the port resets the ESP32; wait for HELLO, then let baseline settle
    t_end = time.time() + 6
    hello = None
    while time.time() < t_end and not hello:
        for ln in port.read_lines():
            if "HELLO" in ln:
                hello = ln[ln.index("HELLO"):]
        time.sleep(0.02)
    print(hello or "(no HELLO seen; continuing)")
    time.sleep(1.5)


def identify(port, labels):
    """Speak 'press the <label> pad', note which seat turns ON. Prints a map."""
    found = {}
    for label in labels:
        print(f"[press the {label} pad]")
        proc = say(f"Press and hold the {label} pad.")
        seats = []
        until = time.time() + 5
        while time.time() < until:
            for ln in port.read_lines():
                p = ln.split()
                if p and p[0] == "P" and len(p) >= 3 and p[2] == "1":
                    seats.append(int(p[1]))
                    print(f"    seat {p[1]} ON")
            time.sleep(0.005)
        if proc:
            proc.wait()
        say("Lift.").wait()
        time.sleep(1.5)
        port.read_lines()
        found[label] = sorted(set(seats))
    say("Done.")
    print("\nMAP")
    ok = True
    for label, seats in found.items():
        good = len(seats) == 1
        ok &= good
        print(f"  {'OK  ' if good else 'FAIL'}  {label:<20} -> seat {seats if seats else 'none'}")
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-p", "--port", default=DEFAULT_PORT)
    ap.add_argument("--seat", type=int, default=0)
    ap.add_argument("--label", help="spoken pad name, e.g. 'green wire'")
    ap.add_argument("--identify", nargs="+", metavar="LABEL",
                    help="map spoken pad names to seats instead of grading one")
    ap.add_argument("--grace", type=float, default=0.8, help="s after each cue before counting")
    args = ap.parse_args()

    port = open_port(args.port)
    wait_hello(port)
    if args.identify:
        ok = identify(port, args.identify)
        port.close()
        sys.exit(0 if ok else 1)
    if args.label:
        say(f"Checking the {args.label} pad.").wait()
    port.write_line("RAW 1")
    os.makedirs("data", exist_ok=True)
    csv_path = f"data/padcheck_seat{args.seat}_{time.strftime('%m%d_%H%M%S')}.csv"
    csv = open(csv_path, "w")

    crosstalk = []

    def pump(until, bucket):
        while time.time() < until:
            for ln in port.read_lines():
                p = ln.split()
                if not p:
                    continue
                if p[0] == "P" and len(p) >= 3 and int(p[1]) == args.seat:
                    bucket.append((time.time(), int(p[2])))
                    print(f"    {'ON ' if p[2] == '1' else 'OFF'}")
                elif p[0] == "P" and len(p) >= 3:
                    crosstalk.append(int(p[1]))
                    print(f"    (seat {p[1]} {'ON' if p[2] == '1' else 'OFF'}: crosstalk)")
                elif p[0] == "R" and len(p) >= 2 + 3 * (args.seat + 1):
                    csv.write(f"{p[1]},{p[2 + 3 * args.seat]}\n")
            time.sleep(0.005)

    results = []
    carry = []
    for text, secs, exp in STEPS:
        if args.label:
            text = text.replace("the pad", f"the {args.label} pad")
        print(f"[{text}]")
        proc = say(text)
        start = time.time()
        evs = []
        pump(start + secs, evs)
        if proc:
            proc.wait()
        # events in the first `grace` s of a step usually belong to the previous cue
        counted = [e for (ts, e) in evs if ts - start >= args.grace]
        early = [e for (ts, e) in evs if ts - start < args.grace]
        if results and early:
            results[-1][2].extend(early)
        results.append([text, exp, carry + counted])
        carry = []

    port.write_line("RAW 0")
    csv.close()
    port.close()
    say("Done.")
    print("\nRESULTS")
    ok_all = True
    for text, exp, evs in results:
        ok = grade(exp, evs)
        ok_all &= ok
        seq = "".join("^" if e == 1 else "v" for e in evs) or "-"
        print(f"  {'PASS' if ok else 'FAIL'}  {text:<62} events: {seq}")
    if crosstalk:
        ok_all = False
        print(f"  FAIL  crosstalk: other seats fired {len(crosstalk)} events (seats {sorted(set(crosstalk))})")
    print(f"\n{'ALL PASS' if ok_all else 'SOME STEPS FAILED'}   raw trace: {csv_path}")
    sys.exit(0 if ok_all else 1)


if __name__ == "__main__":
    main()
