#!/usr/bin/env python3
"""Non-interactive serial capture (stdlib only, macOS/Linux).

  python3 tools/capture.py                 # print lines for 10 s
  python3 tools/capture.py -s 30 --raw     # turn on raw pad stream (RAW 1)
  python3 tools/capture.py --raw --csv pad0.csv   # save "ms,filtered" for seat 0
                                                  # (replay with firmware/tests/run.sh pad0.csv)
  python3 tools/capture.py --send "S 90"   # send a command, then capture

Useful for agents/teammates: unlike `arduino-cli monitor` it exits by itself.
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "laptop"))
from hearth.serial_port import DEFAULT_PORT, open_port  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-p", "--port", default=DEFAULT_PORT)
    ap.add_argument("-s", "--seconds", type=float, default=10)
    ap.add_argument("--raw", action="store_true", help="enable RAW stream")
    ap.add_argument("--csv", help="write seat-0 raw 'ms,value' here")
    ap.add_argument("--send", action="append", default=[], help="command(s) to send first")
    args = ap.parse_args()

    port = open_port(args.port)
    time.sleep(0.3)
    if args.raw:
        port.write_line("RAW 1")
    for c in args.send:
        port.write_line(c)
    csv = open(args.csv, "w") if args.csv else None
    end = time.time() + args.seconds
    try:
        while time.time() < end:
            for line in port.read_lines():
                print(f"{time.time():.2f} {line}", flush=True)
                if csv and line.startswith("R "):
                    parts = line.split()
                    csv.write(f"{parts[1]},{parts[2]}\n")  # ms,raw (seat 0)
            time.sleep(0.01)
    finally:
        if args.raw:
            port.write_line("RAW 0")
        if csv:
            csv.close()
        port.close()


if __name__ == "__main__":
    main()
