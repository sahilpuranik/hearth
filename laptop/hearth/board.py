"""Serial link to the hearth_node firmware, with auto-reconnect.

Runs a reader thread. Parsed events land in `self.events` (a Queue) as tuples:
  ("pad", seat, on_bool)   ("button", id)   ("mic", dbfs_float)   ("hello", dict)
If the cable is pulled or the board resets, it keeps retrying every second and
the app keeps running (simulated seats still work).
"""
from __future__ import annotations

import queue
import threading
import time

from .serial_port import DEFAULT_PORT, open_port


class Board:
    def __init__(self, port: str = DEFAULT_PORT, log=print):
        self.path = port
        self.log = log
        self.events: queue.Queue = queue.Queue()
        self.port = None
        self.caps: dict = {}
        self.last_rx = 0.0
        self.connected = False
        self._lock = threading.Lock()
        self._stop = False
        self._last_servo = None
        threading.Thread(target=self._run, daemon=True).start()

    # -------- outputs (silently dropped when disconnected) --------
    def send(self, line: str):
        with self._lock:
            if not self.port:
                return
            try:
                self.port.write_line(line)
            except OSError:
                self._drop("write failed")

    def servo(self, deg: float):
        deg = int(round(deg))
        if deg != self._last_servo:
            self._last_servo = deg
            self.send(f"S {deg}")

    def frame(self, rgb_list):
        self.send("F " + "".join(f"{r:02x}{g:02x}{b:02x}" for r, g, b in rgb_list))

    def vibrate(self, seat: int, pulses: int = 2):
        self.send(f"V {seat} {pulses}")

    def recalibrate(self):
        self.send("C")

    # -------- reader --------
    def _drop(self, why):
        if self.port:
            self.log(f"[board] disconnected ({why}); retrying")
            try:
                self.port.close()
            except OSError:
                pass
        self.port = None
        self.connected = False
        self._last_servo = None

    def _run(self):
        while not self._stop:
            if not self.port:
                try:
                    p = open_port(self.path)
                    with self._lock:
                        self.port = p
                    self.last_rx = time.monotonic()
                    self.log(f"[board] opened {self.path}")
                except OSError:
                    time.sleep(1.0)
                    continue
            try:
                lines = self.port.read_lines()
            except OSError as ex:
                self._drop(str(ex))
                continue
            now = time.monotonic()
            for ln in lines:
                self.last_rx = now
                self._parse(ln)
            # firmware sends a heartbeat every 1 s; 4 s of nothing = gone
            if self.connected and now - self.last_rx > 4:
                self._drop("no heartbeat")
            time.sleep(0.005)

    def _parse(self, ln: str):
        if "HELLO" in ln:  # may be glued to ESP32 boot garbage
            ln = ln[ln.index("HELLO"):]
            caps = {}
            for tok in ln.split()[2:]:
                if "=" in tok:
                    k, v = tok.split("=", 1)
                    caps[k] = int(v) if v.isdigit() else v
            self.caps = caps
            self.connected = True
            self._last_servo = None
            self.log(f"[board] {ln}")
            self.events.put(("hello", caps))
            return
        p = ln.split()
        if not p:
            return
        try:
            if p[0] == "P" and len(p) >= 3:
                self.connected = True
                self.events.put(("pad", int(p[1]), p[2] == "1"))
            elif p[0] == "B" and len(p) >= 2:
                self.events.put(("button", int(p[1])))
            elif p[0] == "M" and len(p) >= 2:
                self.events.put(("mic", int(p[1]) / 10.0))
            elif p[0] == "H":
                if not self.connected:
                    self.connected = True
                    self.send("?")  # ask for capabilities after a reconnect
            elif p[0] == "ERR":
                self.log(f"[board] {ln}")
        except ValueError:
            pass
